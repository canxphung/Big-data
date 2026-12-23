"""
Hệ thống lập lịch tưới tự động.

Mỗi lịch tưới một zone (`greenhouse_id`/`zone_id`). Đến giờ, lịch gửi lệnh bật bơm của đúng zone đó qua
PumpCommandService với actor `schedule` (ADR-0003: lệnh tay đang giữ quyền thì lịch bị từ chối). Lịch tạo trước khi
có trường zone tưới zone chính `PRIMARY_GREENHOUSE_ID`/`PRIMARY_ZONE_ID` (mặc định gh01/z1), như trước đây.
`start_time` và `days` theo giờ nhà kính (`topology.timezone` của catalog).
"""
import logging
import json
import os
from typing import Callable, Dict, Any, List, Optional
from datetime import datetime, timedelta, timezone
import threading
import time
import uuid
from zoneinfo import ZoneInfo

# Tránh circular import
# from src.infrastructure import ServiceFactory

from config.sensor_catalog import SENSOR_CATALOG
from src.adapters.bigdata.pump_commands import (
    GREENHOUSE_ID_RE,
    IDEMPOTENCY_KEY_RE,
    MAX_DURATION_S,
    ZONE_ID_RE,
    PumpCommandConflict,
)
from src.adapters.cloud.actuators.water_pump import WaterPumpController


logger = logging.getLogger(__name__)

SCHEDULE_TZ = ZoneInfo(SENSOR_CATALOG["topology"]["timezone"])


def validate_zone(greenhouse_id: Any, zone_id: Any, registry: Any = None, redis: Any = None) -> Optional[str]:
    """Lỗi (tiếng Việt) nếu zone không thuộc topology catalog, registry admin hoặc active_zones."""
    if not (isinstance(greenhouse_id, str) and GREENHOUSE_ID_RE.match(greenhouse_id)):
        return "greenhouse_id phải có dạng ghNN"
    if not (isinstance(zone_id, str) and ZONE_ID_RE.match(zone_id)):
        return "zone_id phải có dạng zN"
    topology = SENSOR_CATALOG["topology"]
    if 1 <= int(greenhouse_id[2:]) <= int(topology["greenhouses"]) and \
       1 <= int(zone_id[1:]) <= int(topology["zones_per_greenhouse"]):
        return None
    if registry is not None and registry.is_known_zone(greenhouse_id, zone_id, redis=redis):
        return None
    return (
        f"Không có khu vực {greenhouse_id}/{zone_id} "
        "(chưa có trong catalog mặc định hoặc danh sách nhà kính đã thêm)"
    )


def validate_duration(value: Any) -> Optional[str]:
    if isinstance(value, bool):
        return "Thời lượng phải là số nguyên giây"
    try:
        duration = int(value)
    except (TypeError, ValueError):
        return "Thời lượng phải là số nguyên giây"
    if not 1 <= duration <= MAX_DURATION_S:
        return f"Thời lượng phải trong khoảng 1–{MAX_DURATION_S} giây ({MAX_DURATION_S // 60} phút)"
    return None

class IrrigationScheduler:
    """
    Hệ thống lập lịch tưới tự động.
    """
    
    _instance = None
    
    def __new__(cls, *args, **kwargs):
        """Singleton pattern. Tham số chỉ dùng ở lần khởi tạo đầu (xem __init__)."""
        if cls._instance is None:
            cls._instance = super(IrrigationScheduler, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self, document_store=None, redis_client=None, pump_controller=None, config=None,
                 command_service_provider: Optional[Callable[[], Any]] = None,
                 greenhouse_registry_provider: Optional[Callable[[], Any]] = None):
        """Khởi tạo IrrigationScheduler.

        Các dependency được inject; thiếu thì lấy từ ServiceFactory.
        ``document_store`` là nguồn sự thật của lịch (bền); Redis chỉ là bản sao đọc nhanh.
        ``command_service_provider`` trả PumpCommandService (gọi lúc đến giờ tưới, không gọi khi khởi tạo).
        """
        if self._initialized:
            return
            
        logger.info("Initializing IrrigationScheduler")
        
        # Khởi tạo các services (lazy import để tránh circular import)
        from src.infrastructure import get_service_factory
        factory = get_service_factory()
        self.config = config or factory.get_config_loader()
        self.redis_client = redis_client or factory.create_redis_client()
        self.document_store = document_store or factory.create_document_store("scheduling")
        
        # Khóa Redis cho lịch tưới
        self.redis_key_prefix = self.config.get('redis.key_prefixes.irrigation_schedule', 'schedule:')
        self.redis_schedules_key = f"{self.redis_key_prefix}schedules"
        self.worker_lock_key = f"{self.redis_key_prefix}worker-check-lock"
        self.worker_lock_ttl_s = int(self.config.get('control.scheduler.worker_lock_ttl', 120))
        self.schedule_claim_ttl_s = int(self.config.get('control.scheduler.claim_ttl', 172800))
        
        # Bộ điều khiển bơm cũ (zone chính): chỉ còn dùng để tự tắt các lần bật qua /control/pump
        self.pump_controller = pump_controller or WaterPumpController()
        self._command_service_provider = command_service_provider
        self._greenhouse_registry_provider = greenhouse_registry_provider
        self.default_greenhouse_id = os.getenv("PRIMARY_GREENHOUSE_ID", "gh01")
        self.default_zone_id = os.getenv("PRIMARY_ZONE_ID", "z1")

        # Biến theo dõi trạng thái
        self.schedules = []
        self.background_thread = None
        self.is_running = False
        
        # Lấy interval từ cấu hình
        # Đây là điểm quan trọng: chúng ta sử dụng interval riêng cho schedule check
        # Điều này cho phép kiểm tra lịch tưới thường xuyên hơn (60s) 
        # mà không ảnh hưởng đến các tác vụ khác
        self.check_interval = self.config.get_interval('schedule_check', 60)
        logger.info(f"IrrigationScheduler initialized with check interval: {self.check_interval}s")
        
        # Đọc lịch tưới từ storage
        self.load_schedules()
        
        self._initialized = True
        logger.info(f"IrrigationScheduler initialized with {len(self.schedules)} schedules")
    
    def load_schedules(self) -> None:
        """Đọc lịch tưới từ Redis (bản sao đọc nhanh) rồi document store."""
        try:
            # Thử đọc từ Redis trước
            schedules = self.redis_client.get(self.redis_schedules_key)
            
            if schedules:
                logger.info(f"Loaded {len(schedules)} schedules from Redis")
                self.schedules = schedules
                return
                
            # Nếu không có trong Redis, đọc từ document store
            schedules_data = self.document_store.get("schedules")
            
            if schedules_data:
                if isinstance(schedules_data, dict):
                    # Chuyển đổi từ dict thành list
                    schedules = []
                    for schedule_id, schedule in schedules_data.items():
                        schedule['id'] = schedule_id
                        schedules.append(schedule)
                    
                    self.schedules = schedules
                    
                    # Lưu vào Redis
                    self.redis_client.set(self.redis_schedules_key, self.schedules)
                    
                    logger.info(f"Loaded {len(self.schedules)} schedules from document store")
                else:
                    logger.error(f"Invalid schedules data format: {type(schedules_data)}")
                    self.schedules = []
            else:
                logger.info("No schedules found in storage")
                self.schedules = []
                
        except Exception as e:
            logger.error(f"Error loading schedules: {str(e)}")
            self.schedules = []
    
    def save_schedules(self) -> bool:
        """
        Lưu lịch tưới vào Redis và document store.
        
        Returns:
            bool: Thành công hay thất bại
        """
        try:
            # Lưu vào Redis
            self.redis_client.set(self.redis_schedules_key, self.schedules)
            
            # Lưu vào document store
            schedules_dict = {}
            for schedule in self.schedules:
                schedule_id = schedule.get('id')
                if schedule_id:
                    # Tạo bản sao và loại bỏ trường 'id'
                    schedule_copy = schedule.copy()
                    schedule_copy.pop('id')
                    schedules_dict[schedule_id] = schedule_copy
                    
            self.document_store.set("schedules", schedules_dict)
            
            logger.info(f"Saved {len(self.schedules)} schedules to storage")
            return True
            
        except Exception as e:
            logger.error(f"Error saving schedules: {str(e)}")
            return False
    
    def get_schedules(self) -> List[Dict[str, Any]]:
        """
        Lấy danh sách tất cả lịch tưới.
        
        Returns:
            List các lịch tưới
        """
        # Bản sao từng lịch, kèm zone thực sự tưới (lịch cũ chưa có zone → zone chính)
        return [{**schedule, **self._zone_of(schedule)} for schedule in self.schedules]

    def _zone_of(self, schedule: Dict[str, Any]) -> Dict[str, str]:
        return {
            "greenhouse_id": schedule.get("greenhouse_id") or self.default_greenhouse_id,
            "zone_id": schedule.get("zone_id") or self.default_zone_id,
        }

    def _greenhouse_registry(self):
        if self._greenhouse_registry_provider is not None:
            return self._greenhouse_registry_provider()
        from src.adapters.bigdata.greenhouse_registry import GreenhouseRegistry
        return GreenhouseRegistry(redis_client=self.redis_client)

    def _validate_target(self, data: Dict[str, Any], require_zone: bool) -> Optional[str]:
        """Kiểm tra zone (khi có, hoặc bắt buộc) và thời lượng (khi có)."""
        has_zone = "greenhouse_id" in data or "zone_id" in data
        if require_zone or has_zone:
            raw_redis = getattr(self.redis_client, "redis", None)
            error = validate_zone(
                data.get("greenhouse_id"),
                data.get("zone_id"),
                registry=self._greenhouse_registry(),
                redis=raw_redis,
            )
            if error:
                return error
        if "duration" in data:
            return validate_duration(data["duration"])
        return None
    
    def add_schedule(self, schedule: Dict[str, Any]) -> Dict[str, Any]:
        """
        Thêm lịch tưới mới.
        
        Args:
            schedule: Thông tin lịch tưới
            
        Returns:
            Dict chứa kết quả với 'success', 'message', và 'schedule'
        """
        try:
            # Kiểm tra các trường bắt buộc
            required_fields = ['name', 'days', 'start_time', 'duration']
            
            for field in required_fields:
                if field not in schedule:
                    return {
                        "success": False,
                        "message": f"Missing required field: {field}"
                    }
                    
            # Kiểm tra và chuyển đổi định dạng thời gian
            try:
                # Kiểm tra định dạng thời gian
                datetime.strptime(schedule['start_time'], "%H:%M")
            except ValueError:
                return {
                    "success": False,
                    "message": "Invalid time format. Use HH:MM (24-hour format)"
                }
                
            # Kiểm tra các ngày trong tuần
            valid_days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
            
            if not isinstance(schedule['days'], list):
                return {
                    "success": False,
                    "message": "Days must be a list"
                }
                
            for day in schedule['days']:
                if day.lower() not in valid_days:
                    return {
                        "success": False,
                        "message": f"Invalid day: {day}. Valid days: {valid_days}"
                    }
                    
            # Kiểm tra zone và thời lượng
            error = self._validate_target(schedule, require_zone=True)
            if error:
                return {"success": False, "message": error}
            schedule['duration'] = int(schedule['duration'])

            # Tạo ID mới nếu chưa có
            if 'id' not in schedule:
                schedule['id'] = f"schedule_{int(time.time())}_{len(self.schedules)}"
                
            # Thêm thời gian tạo
            schedule['created_at'] = datetime.now(timezone.utc).isoformat()
            
            # Đặt trạng thái mặc định là active
            if 'active' not in schedule:
                schedule['active'] = True
                
            # Thêm vào danh sách
            self.schedules.append(schedule)
            
            # Lưu thay đổi
            self.save_schedules()
            
            return {
                "success": True,
                "message": "Schedule added successfully",
                "schedule": schedule
            }
            
        except Exception as e:
            logger.error(f"Error adding schedule: {str(e)}")
            return {
                "success": False,
                "message": f"Error adding schedule: {str(e)}"
            }
    
    def update_schedule(self, schedule_id: str, updated_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Cập nhật lịch tưới.
        
        Args:
            schedule_id: ID của lịch tưới
            updated_data: Dữ liệu cập nhật
            
        Returns:
            Dict chứa kết quả với 'success' và 'message'
        """
        try:
            # Tìm lịch trình cần cập nhật
            schedule_index = None
            
            for i, schedule in enumerate(self.schedules):
                if schedule.get('id') == schedule_id:
                    schedule_index = i
                    break
                    
            if schedule_index is None:
                return {
                    "success": False,
                    "message": f"Schedule with ID {schedule_id} not found"
                }
                
            # Kiểm tra định dạng thời gian nếu có
            if 'start_time' in updated_data:
                try:
                    datetime.strptime(updated_data['start_time'], "%H:%M")
                except ValueError:
                    return {
                        "success": False,
                        "message": "Invalid time format. Use HH:MM (24-hour format)"
                    }
                    
            # Kiểm tra các ngày trong tuần nếu có
            if 'days' in updated_data:
                valid_days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
                
                if not isinstance(updated_data['days'], list):
                    return {
                        "success": False,
                        "message": "Days must be a list"
                    }
                    
                for day in updated_data['days']:
                    if day.lower() not in valid_days:
                        return {
                            "success": False,
                            "message": f"Invalid day: {day}. Valid days: {valid_days}"
                        }
                        
            # Kiểm tra zone (đổi zone phải gửi đủ cả hai trường) và thời lượng nếu có
            error = self._validate_target(updated_data, require_zone=False)
            if error:
                return {"success": False, "message": error}
            if 'duration' in updated_data:
                updated_data = {**updated_data, 'duration': int(updated_data['duration'])}

            # Cập nhật dữ liệu
            current_schedule = self.schedules[schedule_index]
            current_schedule.update(updated_data)
            
            # Thêm thời gian cập nhật
            current_schedule['updated_at'] = datetime.now(timezone.utc).isoformat()
            
            # Lưu thay đổi
            self.save_schedules()
            
            return {
                "success": True,
                "message": "Schedule updated successfully",
                "schedule": current_schedule
            }
            
        except Exception as e:
            logger.error(f"Error updating schedule: {str(e)}")
            return {
                "success": False,
                "message": f"Error updating schedule: {str(e)}"
            }
    
    def delete_schedule(self, schedule_id: str) -> Dict[str, Any]:
        """
        Xóa lịch tưới.
        
        Args:
            schedule_id: ID của lịch tưới
            
        Returns:
            Dict chứa kết quả với 'success' và 'message'
        """
        try:
            # Tìm lịch trình cần xóa
            schedule_index = None
            
            for i, schedule in enumerate(self.schedules):
                if schedule.get('id') == schedule_id:
                    schedule_index = i
                    break
                    
            if schedule_index is None:
                return {
                    "success": False,
                    "message": f"Schedule with ID {schedule_id} not found"
                }
                
            # Xóa lịch trình
            deleted_schedule = self.schedules.pop(schedule_index)
            
            # Lưu thay đổi
            self.save_schedules()
            
            return {
                "success": True,
                "message": "Schedule deleted successfully",
                "deleted_schedule": deleted_schedule
            }
            
        except Exception as e:
            logger.error(f"Error deleting schedule: {str(e)}")
            return {
                "success": False,
                "message": f"Error deleting schedule: {str(e)}"
            }
    
    def _claim(self, key: str, ttl_s: int) -> Optional[str]:
        token = uuid.uuid4().hex
        acquired = self.redis_client.redis.set(key, token, nx=True, ex=ttl_s)
        return token if acquired else None

    def _release_claim(self, key: str, token: str) -> None:
        self.redis_client.redis.eval(
            "if redis.call('get', KEYS[1]) == ARGV[1] then "
            "return redis.call('del', KEYS[1]) else return 0 end",
            1, key, token,
        )

    def check_schedules(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """Một worker giữ lease cho cả lượt; mỗi lịch chỉ được claim một lần trong phút đến hạn.

        Giờ và thứ của lịch tính theo múi giờ nhà kính (catalog), không theo múi giờ của container (UTC).
        """
        now = (now or datetime.now(timezone.utc)).astimezone(SCHEDULE_TZ)
        result = {"checked_at": now.isoformat(), "matched_schedules": [], "actions_taken": []}
        token = None
        try:
            token = self._claim(self.worker_lock_key, self.worker_lock_ttl_s)
            if token is None:
                result["skipped"] = "another_worker"
                return result
            return self._check_schedules_locked(now, result)
        except Exception as exc:
            logger.error(f"Cannot acquire irrigation scheduler lease: {exc}")
            result["skipped"] = "lock_unavailable"
            result["error"] = str(exc)
            return result
        finally:
            if token is not None:
                try:
                    self._release_claim(self.worker_lock_key, token)
                except Exception as exc:
                    logger.error(f"Cannot release irrigation scheduler lease: {exc}")

    def _command_service(self):
        if self._command_service_provider is not None:
            return self._command_service_provider()
        from src.infrastructure import get_service_factory
        return get_service_factory().create_pump_command_service()

    def _check_schedules_locked(self, now: datetime, result: Dict[str, Any]) -> Dict[str, Any]:
        """Gửi lệnh bật bơm cho từng lịch đến hạn, mỗi zone tối đa một lịch trong một phút.

        Các zone khác nhau tưới cùng giờ được. Lệnh bị từ chối (zone đang do lệnh tay giữ quyền, Kafka lỗi)
        thì trả lại claim để lượt kiểm tra sau trong cùng phút có thể thử lại.
        """
        current_time = now.strftime("%H:%M")
        current_day = now.strftime("%A").lower()
        minute = now.strftime('%Y%m%dT%H%M')

        # Lần bật qua /control/pump (bộ điều khiển cũ) vẫn cần được tắt đúng hạn; lỗi ở đây không chặn lịch tưới.
        try:
            self.pump_controller.check_scheduled_actions()
        except Exception as exc:  # noqa: BLE001
            logger.error(f"Legacy pump controller check failed: {exc}")

        started_zones = set()
        for schedule in self.schedules:
            if not schedule.get('active', True):
                continue
            if current_day not in [day.lower() for day in schedule.get('days', [])]:
                continue
            if schedule.get('start_time') != current_time:
                continue

            result["matched_schedules"].append(schedule)
            schedule_id = schedule.get('id')
            target = self._zone_of(schedule)
            zone_key = f"{target['greenhouse_id']}/{target['zone_id']}"
            try:
                requested = int(schedule.get('duration', 300))
            except (TypeError, ValueError):
                requested = 300
            # Lịch cũ có thể dài hơn giới hạn của lệnh bơm (giao diện cũ cho tới 120 phút).
            duration = max(1, min(requested, MAX_DURATION_S))
            action = {
                "schedule_id": schedule_id,
                "schedule_name": schedule.get('name'),
                **target,
                "action": "turn_on_pump",
                "duration": duration,
                "success": False,
            }
            result["actions_taken"].append(action)

            if zone_key in started_zones:
                action.update(skipped="zone_already_scheduled",
                              message=f"Zone {zone_key} đã có lịch khác bật trong phút này")
                continue

            if self._greenhouse_registry().is_paused_zone(target['greenhouse_id'], target['zone_id']):
                action.update(skipped="zone_paused",
                              message=f"Khu vực {zone_key} đang tạm ngừng hoạt động")
                continue

            claim_key = f"{self.redis_key_prefix}run:{schedule_id}:{minute}"
            claim_token = self._claim(claim_key, self.schedule_claim_ttl_s)
            if claim_token is None:
                action.update(skipped="already_claimed", message="Lịch đã được xử lý trong phút này")
                continue

            idempotency_key = f"schedule:{schedule_id}:{minute}"
            if not IDEMPOTENCY_KEY_RE.match(idempotency_key):
                idempotency_key = None
            try:
                sent = self._command_service().send(
                    target['greenhouse_id'], target['zone_id'], "on", duration,
                    actor="schedule", idempotency_key=idempotency_key, audit_source="schedule",
                )
            except PumpCommandConflict as exc:
                self._release_claim(claim_key, claim_token)
                action.update(skipped="control_held", message=str(exc))
            except Exception as exc:  # noqa: BLE001 - Kafka/Redis không sẵn sàng hoặc lệnh không hợp lệ
                self._release_claim(claim_key, claim_token)
                logger.error(f"Error executing schedule {schedule_id} for {zone_key}: {exc}")
                action.update(error=str(exc), message=f"Không gửi được lệnh bơm cho {zone_key}: {exc}")
            else:
                started_zones.add(zone_key)
                action.update(success=True, command_id=sent.get("command_id"),
                              message=f"Đã gửi lệnh bật bơm {zone_key} trong {duration} giây")

        return result

    def start_background_checking(self) -> bool:
        """
        Bắt đầu kiểm tra lịch tưới ngầm.
        
        Returns:
            bool: Thành công hay thất bại
        """
        if self.is_running:
            logger.warning("Background schedule checking is already running")
            return False
            
        self.is_running = True
        
        def checking_worker():
            logger.info(f"Starting background schedule checking every {self.check_interval} seconds")
            while self.is_running:
                try:
                    # Kiểm tra lịch trình
                    result = self.check_schedules()
                    
                    # Log thông tin nếu có hành động được thực hiện
                    if result["actions_taken"]:
                        logger.info(f"Schedule check triggered {len(result['actions_taken'])} actions")
                        for action in result["actions_taken"]:
                            logger.info(f"  - {action.get('schedule_name')}: {action.get('message')}")
                except Exception as e:
                    logger.error(f"Error in background schedule checking: {str(e)}")
                    
                # Sleep for the specified interval
                for _ in range(self.check_interval):
                    if not self.is_running:
                        break
                    time.sleep(1)
        
        self.background_thread = threading.Thread(target=checking_worker)
        self.background_thread.daemon = True
        self.background_thread.start()
        
        return True
    
    def stop_background_checking(self) -> bool:
        """
        Dừng kiểm tra lịch tưới ngầm.
        
        Returns:
            bool: Thành công hay thất bại
        """
        if not self.is_running:
            logger.warning("Background schedule checking is not running")
            return False
            
        self.is_running = False
        
        if self.background_thread:
            self.background_thread.join(timeout=5.0)
            
        logger.info("Background schedule checking stopped")
        return True