"""
Module điều khiển máy bơm nước qua ActuatorGateway (lệnh Kafka, trạng thái do thiết bị xác nhận).
"""
import functools
import logging
import threading
import time
from typing import Dict, Any, Optional
from datetime import datetime, timedelta, timezone
import json
# Sử dụng lazy import để tránh circular import
from typing import List

logger = logging.getLogger(__name__)

# source của bộ điều khiển → actor của pump_command.v1 (ưu tiên user > schedule > auto, ADR-0003).
# "system" (tắt khi dừng hệ thống) là lệnh an toàn nên đi với quyền cao nhất.
ACTOR_BY_SOURCE = {"manual": "user", "system": "user", "schedule": "schedule", "auto": "auto"}


def actor_for(source: Optional[str]) -> str:
    return ACTOR_BY_SOURCE.get(source or "manual", "user")


def audit_source_for(source: Optional[str], user_id: Optional[str] = None) -> str:
    if source in ("schedule", "auto", "system", "local"):
        return source
    if source == "manual":
        return "web" if user_id else "unknown"
    return "unknown"


def _locked(method):
    """Giữ `_state_lock` suốt lần gọi: kiểm tra trạng thái và đổi trạng thái là một khối."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._state_lock:
            return method(self, *args, **kwargs)
    return wrapper


class WaterPumpController:
    """
    Điều khiển máy bơm nước qua ActuatorGateway (lệnh Kafka, trạng thái do thiết bị xác nhận).
    """
    
    _instance = None
    # Trạng thái trong bộ nhớ được sửa từ route (threadpool) và luồng lịch tưới. RLock: turn_on/turn_off gọi lại
    # _sync_state_with_device. Ở mức class vì controller là singleton.
    _state_lock = threading.RLock()
    
    def __new__(cls, *args, **kwargs):
        """Singleton pattern. Tham số chỉ dùng ở lần khởi tạo đầu (xem __init__)."""
        if cls._instance is None:
            cls._instance = super(WaterPumpController, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self, actuator=None, document_store=None, redis_client=None, config=None):
        """Khởi tạo WaterPumpController.

        ``actuator`` là ActuatorGateway, ``document_store`` là DocumentStore; thiếu thì
        lấy từ ServiceFactory.
        """
        if self._initialized:
            return
            
        logger.info("Initializing WaterPumpController")
        
        # Khởi tạo các services (lazy import để tránh circular import)
        from src.infrastructure import get_service_factory
        factory = get_service_factory()
        self.config = config or factory.get_config_loader()
        self.actuator = actuator or factory.create_actuator_gateway()
        self.redis_client = redis_client or factory.create_redis_client()
        self.document_store = document_store or factory.create_document_store("irrigation_events")
        
        # Lấy khóa feed từ cấu hình
        self.feed_key = self.config.get_actuator_feed_key("water_pump")
        if not self.feed_key:
            logger.warning("No feed key configured for water pump")
        
        # Khóa Redis cho trạng thái máy bơm
        self.redis_key_prefix = self.config.get('redis.key_prefixes.water_pump_state', 'pump:')
        self.redis_state_key = f"{self.redis_key_prefix}state"
        
        # Giới hạn thời gian tưới bảo vệ (mặc định: 30 phút)
        self.max_runtime = int(self.config.get('control.water_pump.max_runtime', 1800))  # giây
        
        # Thời gian chờ giữa các lần tưới (mặc định: 1 giờ)
        self.min_interval = int(self.config.get('control.water_pump.min_interval', 3600))  # giây
        
        # Các giá trị có thể cấu hình
        # Các giá trị có thể cấu hình
        self.water_rate = float(self.config.get('control.water_pump.water_rate', 0.5))  # lít/giây
        
        # Interval cho việc sync trạng thái với thiết bị
        # Đây là một cải tiến quan trọng: trước đây không có monitoring riêng
        # Giờ chúng ta có thể kiểm tra trạng thái máy bơm thường xuyên hơn
        self.sync_interval = self.config.get_interval('pump_sync', 15)
        
        # Biến để theo dõi monitoring thread
        self._monitoring = False
        self._monitor_thread = None
        self._last_logged_state = None
        
        # Trạng thái hiện tại
        self._current_state = {
            "is_on": False,
            "start_time": None,
            "scheduled_stop_time": None,
            "last_on_time": None,
            "last_off_time": None,
            "total_runtime_seconds": 0,
            "total_water_used": 0.0,  # Lít
            "source": None  # nguồn của lần bật hiện tại; lần tự dừng dùng lại nguồn này
        }
        
        # Đọc trạng thái hiện tại từ Redis
        self._load_state()
        
        # Đồng bộ trạng thái với thiết bị
        self._sync_state_with_device()
        
        self._initialized = True
        logger.info(f"WaterPumpController initialized with feed key: {self.feed_key}")
    
    @staticmethod
    def _parse_timestamp(value: str) -> datetime:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def _load_state(self) -> None:
        """Đọc trạng thái từ Redis."""
        try:
            state = self.redis_client.get(self.redis_state_key)
            if state:
                # Chuyển đổi các trường thời gian từ string về datetime
                if 'start_time' in state and state['start_time']:
                    state['start_time'] = self._parse_timestamp(state['start_time'])
                    
                if 'scheduled_stop_time' in state and state['scheduled_stop_time']:
                    state['scheduled_stop_time'] = self._parse_timestamp(state['scheduled_stop_time'])
                    
                if 'last_on_time' in state and state['last_on_time']:
                    state['last_on_time'] = self._parse_timestamp(state['last_on_time'])
                    
                if 'last_off_time' in state and state['last_off_time']:
                    state['last_off_time'] = self._parse_timestamp(state['last_off_time'])
                    
                self._current_state.update(state)
                logger.debug(f"Loaded pump state from Redis: {self._current_state}")
        except Exception as e:
            logger.error(f"Error loading pump state from Redis: {str(e)}")
    
    def _save_state(self) -> bool:
        """
        Lưu trạng thái vào Redis.
        
        Returns:
            bool: Thành công hay thất bại
        """
        try:
            # Chuyển đổi các trường datetime thành string để lưu vào Redis
            state_to_save = self._current_state.copy()
            
            for key in ['start_time', 'scheduled_stop_time', 'last_on_time', 'last_off_time']:
                if key in state_to_save and state_to_save[key]:
                    state_to_save[key] = state_to_save[key].isoformat()
            
            self.redis_client.set(self.redis_state_key, state_to_save)
            return True
        except Exception as e:
            logger.error(f"Error saving pump state to Redis: {str(e)}")
            return False
    
    def _sync_state_with_device(self) -> None:
        """Đồng bộ trạng thái với trạng thái thiết bị đã xác nhận."""
        try:
            # Lấy trạng thái hiện tại do thiết bị xác nhận
            device_state = self.actuator.get_actuator_state(self.feed_key)
            
            if device_state is None:
                logger.warning("Could not get confirmed pump state from the device for sync")
                return
            if device_state == self._current_state["is_on"]:
                return  # đường thường gặp: không sửa gì nên không cần khóa

            self._reconcile_with_device()
        except Exception as e:
            logger.error(f"Error syncing state with the device: {str(e)}")

    def _reconcile_with_device(self) -> None:
        """Sửa trạng thái cục bộ theo thiết bị. Đọc lại thiết bị sau khi có khóa: luồng khác có thể vừa bật/tắt bơm
        hoặc vừa đồng bộ xong, sửa theo giá trị cũ sẽ cộng thời gian chạy hai lần."""
        with self._state_lock:
            device_state = self.actuator.get_actuator_state(self.feed_key)
            if device_state is None:
                return
            initial_local_is_on = self._current_state["is_on"] # Capture initial state for logging
            if device_state != initial_local_is_on:
                logger.warning(f"Pump state mismatch: Redis={initial_local_is_on}, device={device_state}")
                
                if device_state:
                    # Thiết bị báo bơm bật nhưng Redis ghi tắt
                    if self._current_state["start_time"] is None:
                        self._current_state["start_time"] = datetime.now(timezone.utc)
                        
                    self._current_state["is_on"] = True
                    logger.info("Synced pump state: Updated local state to ON based on the device")
                else:
                    # Thiết bị báo bơm tắt nhưng Redis ghi bật
                    if self._current_state["is_on"] and self._current_state["start_time"]:
                        self._update_runtime()
                        
                    self._current_state["is_on"] = False
                    self._current_state["start_time"] = None
                    self._current_state["scheduled_stop_time"] = None
                    logger.info("Synced pump state: Updated local state to OFF based on the device")
                    
                if not self._save_state():
                    logger.error(
                        f"During state sync (device: {device_state}, Previous local: {initial_local_is_on}), "
                        "failed to persist updated state to Redis. "
                        "In-memory state is updated, but Redis may be inconsistent."
                    )

    def _update_runtime(self) -> None:
        """Cập nhật thời gian chạy khi tắt máy bơm."""
        if self._current_state["start_time"]:
            run_duration = (datetime.now(timezone.utc) - self._current_state["start_time"]).total_seconds()
            
            # Cập nhật tổng thời gian chạy
            self._current_state["total_runtime_seconds"] += run_duration
            
            # Cập nhật lượng nước đã sử dụng
            water_used = run_duration * self.water_rate
            self._current_state["total_water_used"] += water_used
            
            logger.info(f"Pump ran for {run_duration:.1f} seconds, used {water_used:.2f} liters of water")
    
    def _log_irrigation_event(self, duration: float, amount: float, source: str, details: Optional[Dict[str, Any]] = None) -> None:
        """
        Ghi lại sự kiện tưới.
        
        Args:
            duration: Thời gian tưới (giây)
            amount: Lượng nước sử dụng (lít)
            source: Nguồn kích hoạt (manual, schedule, auto)
            details: Thông tin chi tiết bổ sung
        """
        try:
            event = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "duration_seconds": duration,
                "water_amount_liters": amount,
                "source": source,
                "details": details or {}
            }
            
            # Lưu vào document store
            self.document_store.store_irrigation_event(event)
            
            # Lưu vào Redis để truy cập nhanh
            history_key = f"{self.redis_key_prefix}history"
            self.redis_client.redis.lpush(history_key, json.dumps(event))
            # Giữ chỉ 50 sự kiện gần nhất
            self.redis_client.redis.ltrim(history_key, 0, 49)
            
            logger.info(f"Logged irrigation event: {duration:.1f}s, {amount:.2f}L, source: {source}")
        except Exception as e:
            logger.error(f"Error logging irrigation event: {str(e)}")
    
    def _check_safety_constraints(self) -> Dict[str, Any]:
        """
        Kiểm tra các ràng buộc an toàn trước khi bật máy bơm.
        
        Returns:
            Dict với 'can_start' và 'reason' nếu không thể bật
        """
        # Kiểm tra nếu máy bơm đã đang chạy
        if self._current_state["is_on"]:
            return {
                "can_start": False,
                "reason": "already_running"
            }
            
        # Kiểm tra khoảng thời gian tối thiểu giữa các lần tưới
        if self._current_state["last_off_time"]:
            time_since_last_run = (datetime.now(timezone.utc) - self._current_state["last_off_time"]).total_seconds()
            if time_since_last_run < self.min_interval:
                return {
                    "can_start": False,
                    "reason": "min_interval_not_met",
                    "time_remaining": self.min_interval - time_since_last_run
                }
                
        # Tất cả các kiểm tra đã vượt qua
        return {
            "can_start": True
        }
    
    @_locked
    def turn_on(self, duration: int = 300, source: str = "manual", details: Optional[Dict[str, Any]] = None,
                user_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Bật máy bơm nước.
        
        Args:
            duration: Thời gian tưới (giây)
            source: Nguồn kích hoạt (manual, schedule, auto)
            details: Thông tin chi tiết bổ sung
            
        Returns:
            Dict chứa kết quả với 'success', 'message', và các thông tin khác
        """
        if not self.feed_key:
            return {
                "success": False,
                "message": "No feed key configured for water pump"
            }
            
        # Đồng bộ trạng thái trước khi thực hiện thay đổi
        self._sync_state_with_device()
        
        # Kiểm tra các ràng buộc an toàn
        safety_check = self._check_safety_constraints()
        if not safety_check["can_start"]:
            return {
                "success": False,
                "message": f"Cannot start pump: {safety_check['reason']}",
                "details": safety_check
            }
            
        # Giới hạn thời gian tưới tối đa
        if duration > self.max_runtime:
            duration = self.max_runtime
            logger.warning(f"Requested duration exceeded maximum limit, using {duration}s instead")
            
        try:
            # Gửi lệnh bật máy bơm qua Kafka: thiết bị tự tắt sau duration
            eff_audit_source = audit_source_for(source, user_id)
            result = self.actuator.turn_actuator_on(
                self.feed_key,
                duration_s=duration,
                actor=actor_for(source),
                audit_source=eff_audit_source,
                audit_user_id=user_id if eff_audit_source == "web" else None,
            )
            
            if result:
                # Cập nhật trạng thái
                now = datetime.now(timezone.utc)
                scheduled_stop = now + timedelta(seconds=duration)
                
                self._current_state["is_on"] = True
                self._current_state["start_time"] = now
                self._current_state["scheduled_stop_time"] = scheduled_stop
                self._current_state["last_on_time"] = now
                self._current_state["source"] = source
                
                # Lưu trạng thái
                self._save_state()
                
                return {
                    "success": True,
                    "message": f"Water pump turned ON for {duration} seconds",
                    "start_time": now.isoformat(),
                    "scheduled_stop_time": scheduled_stop.isoformat(),
                    "duration": duration
                }
            else:
                return {
                    "success": False,
                    "message": getattr(self.actuator, "last_error", None) or "Failed to turn ON water pump through the device gateway"
                }
                
        except Exception as e:
            logger.error(f"Error turning ON water pump: {str(e)}")
            return {
                "success": False,
                "message": f"Error: {str(e)}"
            }
    
    @_locked
    def turn_off(self, source: str = "manual", details: Optional[Dict[str, Any]] = None,
                 user_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Tắt máy bơm nước.
        
        Args:
            source: Nguồn kích hoạt (manual, schedule, auto)
            details: Thông tin chi tiết bổ sung
            
        Returns:
            Dict chứa kết quả với 'success', 'message', và các thông tin khác
        """
        if not self.feed_key:
            return {
                "success": False,
                "message": "No feed key configured for water pump"
            }
            
        # Đồng bộ trạng thái trước khi thực hiện thay đổi
        self._sync_state_with_device()
        
        # Kiểm tra xem máy bơm có đang chạy không
        if not self._current_state["is_on"]:
            return {
                "success": False,
                "message": "Water pump is already OFF"
            }
            
        try:
            # Gửi lệnh tắt máy bơm
            eff_audit_source = audit_source_for(source, user_id)
            result = self.actuator.turn_actuator_off(
                self.feed_key,
                actor=actor_for(source),
                audit_source=eff_audit_source,
                audit_user_id=user_id if eff_audit_source == "web" else None,
            )
            
            if result:
                # Tính toán thời gian chạy
                start_time = self._current_state["start_time"]
                now = datetime.now(timezone.utc)
                
                if start_time:
                    run_duration = (now - start_time).total_seconds()
                    water_used = run_duration * self.water_rate
                    
                    # Cập nhật tổng thời gian chạy và lượng nước
                    self._current_state["total_runtime_seconds"] += run_duration
                    self._current_state["total_water_used"] += water_used
                    
                    # Ghi lại sự kiện tưới
                    self._log_irrigation_event(run_duration, water_used, source, details)
                else:
                    run_duration = 0
                    water_used = 0
                
                # Cập nhật trạng thái
                self._current_state["is_on"] = False
                self._current_state["start_time"] = None
                self._current_state["scheduled_stop_time"] = None
                self._current_state["last_off_time"] = now
                
                # Lưu trạng thái
                self._save_state()
                
                return {
                    "success": True,
                    "message": "Water pump turned OFF",
                    "run_duration": run_duration,
                    "water_used": water_used,
                    "stop_time": now.isoformat()
                }
            else:
                return {
                    "success": False,
                    "message": getattr(self.actuator, "last_error", None) or "Failed to turn OFF water pump through the device gateway"
                }
                
        except Exception as e:
            logger.error(f"Error turning OFF water pump: {str(e)}")
            return {
                "success": False,
                "message": f"Error: {str(e)}"
            }
    
    def get_status(self) -> Dict[str, Any]:
        """
        Lấy trạng thái hiện tại của máy bơm nước.
        
        Returns:
            Dict chứa trạng thái hiện tại
        """
        # Đồng bộ trạng thái với thiết bị
        self._sync_state_with_device()
        
        status = self._current_state.copy()
        
        # Tính toán thông tin bổ sung
        if status["is_on"] and status["start_time"]:
            # Tính thời gian đã chạy
            current_runtime = (datetime.now(timezone.utc) - status["start_time"]).total_seconds()
            status["current_runtime_seconds"] = current_runtime
            status["current_water_used"] = current_runtime * self.water_rate
            
            # Tính thời gian còn lại
            if status["scheduled_stop_time"]:
                remaining = (status["scheduled_stop_time"] - datetime.now(timezone.utc)).total_seconds()
                status["remaining_seconds"] = max(0, remaining)
            else:
                status["remaining_seconds"] = None
        else:
            status["current_runtime_seconds"] = 0
            status["current_water_used"] = 0
            status["remaining_seconds"] = None
            
        # Chuyển đổi datetime thành string cho JSON
        for key in ['start_time', 'scheduled_stop_time', 'last_on_time', 'last_off_time']:
            if key in status and status[key]:
                status[key] = status[key].isoformat()
                
        # Trạng thái do thiết bị xác nhận (Redis, ghi từ iot.actuator.state)
        try:
            device_state = self.actuator.get_actuator_state(self.feed_key)
            status["device_state"] = device_state
            status["state_synced"] = (device_state == status["is_on"]) # status["is_on"] is already the synced state
        except Exception:
            status["device_state"] = None
            status["state_synced"] = False # Không đọc được trạng thái thiết bị thì không xác nhận được đồng bộ
            
        return status
    
    @_locked
    def check_scheduled_actions(self) -> Dict[str, Any]:
        """
        Kiểm tra và thực hiện các hành động theo lịch.
        
        Returns:
            Dict chứa kết quả kiểm tra
        """
        # Đồng bộ trạng thái trước khi kiểm tra
        self._sync_state_with_device()
        
        result = {
            "actions_taken": [],
            "state_before": self._current_state["is_on"]
        }
        
        # Kiểm tra nếu cần tắt máy bơm
        if (
            self._current_state["is_on"] and 
            self._current_state["scheduled_stop_time"] and 
            datetime.now(timezone.utc) >= self._current_state["scheduled_stop_time"]
        ):
            # Đến thời điểm tắt máy bơm
            # Dừng theo thời lượng của chính lần bật này: dùng lại nguồn của nó (lệnh thủ công không bị hạ quyền).
            stop_result = self.turn_off(source=self._current_state.get("source") or "schedule",
                                        details={"reason": "scheduled_stop"})
            
            result["actions_taken"].append({
                "action": "stop_pump",
                "success": stop_result["success"],
                "time": datetime.now(timezone.utc).isoformat(),
                "details": stop_result
            })
            
        # Cập nhật kết quả
        result["state_after"] = self._current_state["is_on"]
        
        return result
    
    def get_irrigation_history(self, limit: int = 10) -> List[Dict[str, Any]]:
        """
        Lấy lịch sử tưới gần đây.
        
        Args:
            limit: Số lượng bản ghi tối đa
            
        Returns:
            List chứa lịch sử tưới
        """
        try:
            # Thử lấy từ Redis trước (nhanh hơn)
            history_key = f"{self.redis_key_prefix}history"
            events_json = self.redis_client.redis.lrange(history_key, 0, limit - 1)
            
            if events_json:
                # Chuyển đổi từ JSON
                # redis lrange returns list of strings (or bytes if decode_responses=False)
                # Assuming redis_client.redis is a raw redis client and might return bytes or already decoded strings
                return [json.loads(event_str) for event_str in events_json]
            
            # Nếu không có trong Redis, lấy từ document store
            return self.document_store.get_irrigation_history(limit)
            
        except Exception as e:
            logger.error(f"Error getting irrigation history: {str(e)}")
            return []
    
    def calculate_statistics(self) -> Dict[str, Any]:
        """
        Tính toán thống kê về việc sử dụng máy bơm.
        
        Returns:
            Dict chứa thống kê
        """
        stats = {
            "total_runtime_seconds": self._current_state["total_runtime_seconds"],
            "total_runtime_hours": self._current_state["total_runtime_seconds"] / 3600,
            "total_water_used_liters": self._current_state["total_water_used"],
            "current_status": "ON" if self._current_state["is_on"] else "OFF"
        }
        
        # Lấy lịch sử tưới
        history = self.get_irrigation_history(limit=50)
        
        if history:
            # Tính thống kê cho 24 giờ qua
            now = datetime.now(timezone.utc)
            day_ago = now - timedelta(days=1)
            
            events_24h = [
                event for event in history
                if self._parse_timestamp(event["timestamp"]) >= day_ago
            ]
            
            stats["events_last_24h"] = len(events_24h)
            stats["runtime_last_24h"] = sum(event["duration_seconds"] for event in events_24h)
            stats["water_used_last_24h"] = sum(event["water_amount_liters"] for event in events_24h)
            
            # Tính trung bình
            if history: # This 'if history:' is redundant because it's inside 'if history:'
                stats["avg_duration_per_event"] = sum(event["duration_seconds"] for event in history) / len(history) if len(history) > 0 else 0
                stats["avg_water_per_event"] = sum(event["water_amount_liters"] for event in history) / len(history) if len(history) > 0 else 0
            
        return stats