"""
Hệ thống quyết định tưới nước tự động dựa trên phân tích môi trường.
"""
import logging
import json
import math
import threading
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone

# Tránh circular import
# from src.infrastructure import ServiceFactory
from src.core.data import (
    DataManager,
    SensorType,
    SensorStatus
)
from src.core.environment import EnvironmentAnalyzer
from src.adapters.cloud.actuators.water_pump import WaterPumpController
from src.adapters.bigdata.pump_commands import MAX_DURATION_S

logger = logging.getLogger(__name__)

# Cấu hình do người dùng sửa (PUT /control/auto, POST /control/auto/enable|disable) lưu ở document store
# `irrigation_decisions/config` và được nạp lại khi khởi động; trước đây chỉ ghi mà không đọc, nên mỗi lần
# deploy/restart lại về mặc định (tắt, 20/30/50).
CONFIG_PATH = "config"
MOISTURE_KEYS = ("critical", "low", "optimal")
DURATION_KEYS = ("light", "normal", "heavy")
MOISTURE_LABELS = {"critical": "Nguy cấp", "low": "Thấp", "optimal": "Tối ưu"}
DURATION_LABELS = {"light": "tưới nhẹ", "normal": "tưới vừa", "heavy": "tưới nhiều"}
MIN_DECISION_INTERVAL_S = 60


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_auto_config(thresholds: Dict[str, Any], durations: Dict[str, Any], interval: Any) -> Optional[str]:
    """Trả thông báo lỗi (tiếng Việt) nếu cấu hình tưới tự động không hợp lệ, None nếu hợp lệ."""
    for key in MOISTURE_KEYS:
        value = thresholds.get(key)
        if not _is_number(value) or not 0 <= value <= 100:
            return f"Ngưỡng {MOISTURE_LABELS[key]} phải là số từ 0 đến 100."
    if not thresholds["critical"] < thresholds["low"] < thresholds["optimal"]:
        return "Ngưỡng độ ẩm phải theo thứ tự Nguy cấp < Thấp < Tối ưu."
    for key in DURATION_KEYS:
        value = durations.get(key)
        if not _is_int(value) or not 1 <= value <= MAX_DURATION_S:
            return f"Thời lượng {DURATION_LABELS[key]} phải là số giây nguyên từ 1 đến {MAX_DURATION_S}."
    if not _is_int(interval) or interval < MIN_DECISION_INTERVAL_S:
        return f"Khoảng cách giữa hai lần quyết định phải là số giây nguyên, ít nhất {MIN_DECISION_INTERVAL_S}."
    return None

class IrrigationDecisionMaker:
    """
    Hệ thống quyết định tưới nước tự động.
    """
    
    _instance = None
    
    def __new__(cls, *args, **kwargs):
        """Singleton pattern. Tham số chỉ dùng ở lần khởi tạo đầu."""
        if cls._instance is None:
            cls._instance = super(IrrigationDecisionMaker, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self, data_manager=None, environment_analyzer=None, pump_controller=None,
                 document_store=None, redis_client=None, config=None):
        """Khởi tạo IrrigationDecisionMaker với dependency inject được."""
        if self._initialized:
            return
            
        logger.info("Initializing IrrigationDecisionMaker")
        
        from src.infrastructure import get_service_factory
        factory = get_service_factory()
        self.config = config or factory.get_config_loader()
        self.redis_client = redis_client or factory.create_redis_client()
        self.document_store = document_store or factory.create_document_store("irrigation_decisions")
        
        # Khóa Redis
        self.redis_key_prefix = self.config.get('redis.key_prefixes.irrigation_decisions', 'decision:')
        self.redis_last_decision_key = f"{self.redis_key_prefix}last"
        self.redis_history_key = f"{self.redis_key_prefix}history"
        
        self.data_manager = data_manager or DataManager()
        self.environment_analyzer = environment_analyzer or EnvironmentAnalyzer()
        self.pump_controller = pump_controller or WaterPumpController()
        
        # Cấu hình tưới
        # Lấy interval từ cấu hình - đây là một cải tiến quan trọng
        # Trước đây, min_decision_interval được hard-code là 3600 giây (1 giờ)
        # Giờ chúng ta lấy từ cấu hình, cho phép điều chỉnh linh hoạt
        self.min_decision_interval = self.config.get_interval('auto_decision', 900)
        logger.info(f"Decision maker minimum interval: {self.min_decision_interval}s")
        
        # Trạng thái tưới tự động
        self.enabled = bool(self.config.get('control.auto_irrigation.enabled', False))
        
        # Tham số tưới
        self.moisture_thresholds = {
            "critical": float(self.config.get('control.auto_irrigation.moisture_critical', 20.0)),
            "low": float(self.config.get('control.auto_irrigation.moisture_low', 30.0)),
            "optimal": float(self.config.get('control.auto_irrigation.moisture_optimal', 50.0))
        }
        
        self.watering_durations = {
            "light": int(self.config.get('control.auto_irrigation.duration_light', 60)),  # 1 phút
            "normal": int(self.config.get('control.auto_irrigation.duration_normal', 180)),  # 3 phút
            "heavy": int(self.config.get('control.auto_irrigation.duration_heavy', 300))  # 5 phút
        }

        self._config_lock = threading.Lock()
        self._load_stored_config()

        self._initialized = True
        logger.info("IrrigationDecisionMaker initialized")
    
    def is_auto_irrigation_enabled(self) -> bool:
        """
        Kiểm tra xem tưới tự động có được bật không.
        
        Returns:
            bool: True nếu tưới tự động được bật
        """
        return self.enabled
    
    def _merged(self, changes: Dict[str, Any]) -> Dict[str, Any]:
        """Cấu hình hiện tại cộng các thay đổi (bỏ qua giá trị None và khóa lạ), chưa kiểm tra."""
        thresholds = dict(self.moisture_thresholds)
        incoming = changes.get("moisture_thresholds")
        if isinstance(incoming, dict):
            thresholds.update({key: value for key, value in incoming.items() if key in MOISTURE_KEYS})
        elif incoming is not None:
            thresholds = {}
        durations = dict(self.watering_durations)
        incoming = changes.get("watering_durations")
        if isinstance(incoming, dict):
            durations.update({key: value for key, value in incoming.items() if key in DURATION_KEYS})
        elif incoming is not None:
            durations = {}
        enabled = changes.get("enabled")
        interval = changes.get("min_decision_interval")
        return {
            "enabled": self.enabled if enabled is None else enabled,
            "min_decision_interval": self.min_decision_interval if interval is None else interval,
            "moisture_thresholds": thresholds,
            "watering_durations": durations,
        }

    def _apply(self, merged: Dict[str, Any]) -> None:
        self.enabled = bool(merged["enabled"])
        self.min_decision_interval = int(merged["min_decision_interval"])
        self.moisture_thresholds = {key: float(merged["moisture_thresholds"][key]) for key in MOISTURE_KEYS}
        self.watering_durations = {key: int(merged["watering_durations"][key]) for key in DURATION_KEYS}

    def _store(self, merged: Dict[str, Any]) -> None:
        """Ghi cả document một lượt (giữ tên khóa cũ để đọc được dữ liệu đã lưu trước đây)."""
        self.document_store.set(CONFIG_PATH, {
            "auto_irrigation_enabled": bool(merged["enabled"]),
            "min_decision_interval": int(merged["min_decision_interval"]),
            "moisture_thresholds": {key: float(merged["moisture_thresholds"][key]) for key in MOISTURE_KEYS},
            "watering_durations": {key: int(merged["watering_durations"][key]) for key in DURATION_KEYS},
        })

    def _load_stored_config(self) -> None:
        """Nạp cấu hình đã lưu; phần không hợp lệ thì giữ mặc định và ghi log."""
        try:
            stored = self.document_store.get(CONFIG_PATH)
        except Exception as exc:  # noqa: BLE001 - mất Redis lúc khởi động không được làm hỏng service
            logger.warning("Không đọc được cấu hình tưới tự động đã lưu (%s); dùng mặc định", type(exc).__name__)
            return
        if not isinstance(stored, dict):
            return
        enabled = stored.get("auto_irrigation_enabled")
        if isinstance(enabled, bool):
            self.enabled = enabled
        merged = self._merged({
            "min_decision_interval": stored.get("min_decision_interval"),
            "moisture_thresholds": stored.get("moisture_thresholds"),
            "watering_durations": stored.get("watering_durations"),
        })
        error = validate_auto_config(
            merged["moisture_thresholds"], merged["watering_durations"], merged["min_decision_interval"])
        if error:
            logger.warning("Bỏ ngưỡng/thời lượng tưới tự động đã lưu vì không hợp lệ: %s", error)
            return
        self._apply(merged)
        logger.info("Loaded stored auto irrigation config (enabled=%s)", self.enabled)

    def enable_auto_irrigation(self, enabled: bool = True) -> Dict[str, Any]:
        """
        Bật/tắt tưới tự động và lưu lại để còn hiệu lực sau khi khởi động lại.

        Returns:
            Dict chứa kết quả; lưu thất bại thì trạng thái không đổi và có error="storage".
        """
        with self._config_lock:
            merged = self._merged({"enabled": bool(enabled)})
            try:
                self._store(merged)
            except Exception as exc:  # noqa: BLE001
                logger.error("Error saving auto irrigation state: %s", type(exc).__name__)
                return {
                    "success": False,
                    "error": "storage",
                    "message": "Không lưu được trạng thái tưới tự động, thử lại sau.",
                    "enabled": self.enabled,
                }
            self.enabled = bool(enabled)

        logger.info(f"Auto irrigation {'enabled' if self.enabled else 'disabled'}")
        return {
            "success": True,
            "message": f"Auto irrigation {'enabled' if self.enabled else 'disabled'}",
            "enabled": self.enabled,
        }

    def get_configuration(self) -> Dict[str, Any]:
        """
        Lấy cấu hình tưới tự động.
        
        Returns:
            Dict chứa cấu hình
        """
        return {
            "enabled": self.enabled,
            "min_decision_interval_seconds": self.min_decision_interval,
            "moisture_thresholds": self.moisture_thresholds,
            "watering_durations": self.watering_durations
        }
    
    def update_configuration(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Cập nhật cấu hình tưới tự động: kiểm tra toàn bộ, lưu, rồi mới áp dụng.

        Returns:
            Dict chứa kết quả; thất bại thì cấu hình không đổi và error là "invalid" hoặc "storage".
        """
        with self._config_lock:
            merged = self._merged(config)
            if not isinstance(merged["enabled"], bool):
                error = "Trường enabled phải là true hoặc false."
            else:
                error = validate_auto_config(
                    merged["moisture_thresholds"], merged["watering_durations"], merged["min_decision_interval"])
            if error:
                return {"success": False, "error": "invalid", "message": error, "config": self.get_configuration()}
            try:
                self._store(merged)
            except Exception as exc:  # noqa: BLE001
                logger.error("Error saving auto irrigation config: %s", type(exc).__name__)
                return {
                    "success": False,
                    "error": "storage",
                    "message": "Không lưu được cấu hình tưới tự động, thử lại sau.",
                    "config": self.get_configuration(),
                }
            self._apply(merged)

        logger.info("Updated auto irrigation configuration")
        return {
            "success": True,
            "message": "Configuration updated successfully",
            "config": self.get_configuration()
        }
    
    def get_last_decision(self) -> Optional[Dict[str, Any]]:
        """
        Lấy quyết định tưới gần đây nhất.
        
        Returns:
            Dict chứa quyết định gần đây nhất hoặc None
        """
        try:
            # Thử lấy từ Redis
            last_decision = self.redis_client.get(self.redis_last_decision_key)
            
            if last_decision:
                return last_decision
                
            # Nếu không có trong cache Redis, lấy từ DocumentStore
            last_decision = self.document_store.get("last_decision")
            
            # Lưu vào Redis để truy cập nhanh lần sau
            if last_decision:
                self.redis_client.set(self.redis_last_decision_key, last_decision)
                
            return last_decision
            
        except Exception as e:
            logger.error(f"Error getting last decision: {str(e)}")
            return None
    
    def can_make_decision(self) -> Dict[str, Any]:
        """
        Kiểm tra xem có thể đưa ra quyết định tưới không.
        
        Returns:
            Dict chứa kết quả kiểm tra
        """
        # Kiểm tra xem tưới tự động có bật không
        if not self.enabled:
            return {
                "can_decide": False,
                "reason": "auto_irrigation_disabled"
            }
            
        # Kiểm tra xem máy bơm có đang chạy không
        pump_status = self.pump_controller.get_status()
        if pump_status["is_on"]:
            return {
                "can_decide": False,
                "reason": "pump_already_running"
            }
            
        # Kiểm tra thời gian tối thiểu giữa các quyết định
        last_decision = self.get_last_decision()
        
        if last_decision:
            last_time = datetime.fromisoformat(last_decision.get("timestamp"))
            if last_time.tzinfo is None:
                last_time = last_time.replace(tzinfo=timezone.utc)
            time_since_last = (datetime.now(timezone.utc) - last_time).total_seconds()
            
            if time_since_last < self.min_decision_interval:
                return {
                    "can_decide": False,
                    "reason": "min_interval_not_met",
                    "time_remaining": self.min_decision_interval - time_since_last,
                    "last_decision": last_decision
                }
                
        # Kiểm tra xem có dữ liệu cảm biến độ ẩm đất không
        soil_reading = self.data_manager.collectors[SensorType.SOIL_MOISTURE].get_latest_reading_from_cache()
        
        if not soil_reading:
            return {
                "can_decide": False,
                "reason": "no_soil_moisture_data"
            }
            
        # Tất cả các điều kiện đã đáp ứng
        return {
            "can_decide": True
        }
    
    def _get_ai_recommendation(self) -> Optional[Dict[str, Any]]:
        """Lấy khuyến nghị AI gần đây nhất từ Redis."""
        recommendation_key = f"{self.redis_key_prefix}ai_recommendation"
        recommendation = self.redis_client.get(recommendation_key)
        
        # Xóa khuyến nghị sau khi đã sử dụng
        if recommendation:
            self.redis_client.delete(recommendation_key)
        
        return recommendation
    
    def make_decision(self) -> Dict[str, Any]:
        """
        Đưa ra quyết định tưới nước dựa trên phân tích môi trường.
        
        Returns:
            Dict chứa quyết định tưới
        """
        now = datetime.now(timezone.utc)
        
        # Kiểm tra điều kiện trước khi quyết định
        check_result = self.can_make_decision()
        
        if not check_result["can_decide"]:
            return {
                "success": False,
                "timestamp": now.isoformat(),
                "message": f"Cannot make decision: {check_result['reason']}",
                "details": check_result
            }
            
        try:
            # Thu thập và phân tích dữ liệu môi trường
            logger.info("Making irrigation decision based on environment analysis")
            
            # Lấy snapshot môi trường
            snapshot = self.data_manager.get_environment_snapshot(collect_if_needed=True)
            
            # Phân tích snapshot
            analysis = self.environment_analyzer.analyze_snapshot(snapshot)
            
            # Lấy khuyến nghị tưới từ phân tích
            irrigation_rec = analysis.get("irrigation_recommendation", {})
            ai_recommendation = self._get_ai_recommendation()
    
            
            # Tạo quyết định
            decision = {
                "timestamp": now.isoformat(),
                "needs_water": irrigation_rec.get("needs_water", False),
                "urgency": irrigation_rec.get("urgency", "none"),
                "reason": irrigation_rec.get("reason", ""),
                "water_amount": irrigation_rec.get("recommended_water_amount", "none"),
                "analysis_summary": {
                    "overall_status": analysis.get("overall_status"),
                    "soil_moisture": None
                },
                "action_taken": None
            }

            # Ai recommendation
            if ai_recommendation:
                # Nếu có khuyến nghị AI gần đây và đáng tin cậy
                ai_confidence = ai_recommendation.get("confidence", 0)
                ai_should_irrigate = ai_recommendation.get("should_irrigate", False)
                ai_duration = ai_recommendation.get("duration_minutes", 0)
                
                if ai_confidence >= self.config.get('control.ai_recommendation.min_confidence', 0.7):
                    logger.info(f"Using AI recommendation: irrigate={ai_should_irrigate}, duration={ai_duration}min")
                    
                    # Ghi đè quyết định với khuyến nghị AI
                    decision["needs_water"] = ai_should_irrigate
                    decision["water_amount"] = "heavy" if ai_duration > 15 else "moderate" if ai_duration > 5 else "light"
                    decision["reason"] = ai_recommendation.get("reason", decision["reason"]) + " (AI recommended)"
            
            # Thêm dữ liệu độ ẩm đất vào tóm tắt
            if snapshot.soil_moisture:
                decision["analysis_summary"]["soil_moisture"] = {
                    "value": snapshot.soil_moisture.value,
                    "unit": snapshot.soil_moisture.unit,
                    "status": snapshot.soil_moisture.status
                }
                
            # Xác định xem có cần tưới không
            if decision["needs_water"]:
                # Xác định thời lượng tưới dựa trên mức độ khẩn cấp
                watering_amount = decision["water_amount"]
                
                if watering_amount == "heavy":
                    duration = self.watering_durations["heavy"]
                elif watering_amount == "moderate":
                    duration = self.watering_durations["normal"]
                else:
                    duration = self.watering_durations["light"]
                    
                # Kích hoạt máy bơm
                pump_result = self.pump_controller.turn_on(
                    duration=duration,
                    source="auto",
                    details={
                        "decision_timestamp": now.isoformat(),
                        "urgency": decision["urgency"],
                        "reason": decision["reason"]
                    }
                )
                
                # Cập nhật kết quả
                decision["action_taken"] = {
                    "action": "irrigation_started",
                    "duration": duration,
                    "success": pump_result["success"],
                    "message": pump_result["message"]
                }
                
                logger.info(f"Auto irrigation decision: WATER for {duration}s (Reason: {decision['reason']})")
            else:
                logger.info("Auto irrigation decision: NO WATER NEEDED")
                decision["action_taken"] = {
                    "action": "no_action",
                    "message": "No irrigation needed"
                }
                
            # Lưu quyết định
            self._save_decision(decision)
            
            return {
                "success": True,
                "decision": decision
            }
            
        except Exception as e:
            logger.error(f"Error making irrigation decision: {str(e)}")
            return {
                "success": False,
                "timestamp": now.isoformat(),
                "message": f"Error: {str(e)}"
            }
    
    def _save_decision(self, decision: Dict[str, Any]) -> None:
        """
        Lưu quyết định tưới vào storage.
        
        Args:
            decision: Quyết định cần lưu
        """
        try:
            # Lưu vào Redis
            self.redis_client.set(self.redis_last_decision_key, decision)
            
            # Thêm vào danh sách lịch sử
            self.redis_client.redis.lpush(self.redis_history_key, json.dumps(decision))
            # Giữ chỉ 100 quyết định gần nhất
            self.redis_client.redis.ltrim(self.redis_history_key, 0, 99)
            
            # Lưu vào DocumentStore
            self.document_store.set("last_decision", decision)
            self.document_store.push("decision_history", decision)
            
            logger.debug(f"Saved irrigation decision at {decision['timestamp']}")
            
        except Exception as e:
            logger.error(f"Error saving decision: {str(e)}")
    
    def get_decision_history(self, limit: int = 10) -> List[Dict[str, Any]]:
        """
        Lấy lịch sử quyết định tưới.
        
        Args:
            limit: Số lượng bản ghi tối đa
            
        Returns:
            List chứa lịch sử quyết định
        """
        try:
            # Thử lấy từ Redis
            history = self.redis_client.redis.lrange(self.redis_history_key, 0, limit - 1)
            
            if history:
                return [json.loads(item) for item in history]
                
            # Nếu không có trong cache Redis, lấy từ DocumentStore
            history_data = self.document_store.get("decision_history", default={})
            
            if not history_data:
                return []
                
            # Chuyển đổi từ dict thành list
            history = []
            for key, value in history_data.items():
                if isinstance(value, dict):
                    value["id"] = key
                    history.append(value)
                    
            # Sắp xếp theo thời gian giảm dần
            history.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
            
            # Giới hạn số lượng
            return history[:limit]
            
        except Exception as e:
            logger.error(f"Error getting decision history: {str(e)}")
            return []