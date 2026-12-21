"""SensorSource + ActuatorGateway cho zone chính, đọc trạng thái Big Data trong Redis.

Chỉ phơi bày trạng thái *đã quan sát* trong Redis. Lệnh bơm đi qua PumpCommandService (Kafka →
bridge → MQTT); `True` chỉ có nghĩa là lệnh đã vào hàng đợi. Trạng thái bơm đọc từ Redis do thiết bị
xác nhận, không suy ra từ lệnh. Không có Kafka thì lệnh bị từ chối (`False`), không ghi trạng thái giả.
"""
import logging
import os
from typing import Any, Callable, Dict, List, Optional

from src.adapters.bigdata.redis_latest_repository import RedisLatestRepository

logger = logging.getLogger(__name__)


class BigDataDeviceAdapter:
    # Tên dài/cụ thể trước để "soil_temperature" không bị khớp thành "temperature".
    SENSOR_NAMES = ("soil_temperature", "soil_moisture", "soil_ph", "soil_ec", "water_level", "water_flow",
                    "temperature", "humidity", "light", "co2")

    def __init__(
        self,
        repository: Optional[RedisLatestRepository] = None,
        greenhouse_id: Optional[str] = None,
        zone_id: Optional[str] = None,
        command_service_provider: Optional[Callable[[], Any]] = None,
    ):
        if repository is None:
            from src.infrastructure.database.connections import get_redis_client
            repository = RedisLatestRepository(lambda: get_redis_client().redis)
        self.repository = repository
        self.greenhouse_id = greenhouse_id or os.getenv("PRIMARY_GREENHOUSE_ID", "gh01")
        self.zone_id = zone_id or os.getenv("PRIMARY_ZONE_ID", "z1")
        self._command_service_provider = command_service_provider
        self.last_error: Optional[str] = None  # lý do lệnh gần nhất bị từ chối, cho bộ điều khiển hiển thị
        # Bộ điều khiển bơm cũ không truyền thời lượng; thiết bị tự tắt sau ngần này giây.
        self.default_duration_s = int(os.getenv("PUMP_DEFAULT_DURATION_S", "300"))

    def check_connection(self) -> bool:
        try:
            return bool(self.repository.ping())
        except Exception:
            return False

    @classmethod
    def _feed_to_sensor_type(cls, feed_key: str) -> str:
        key = (feed_key or "").lower().replace("-", "_")
        for sensor in cls.SENSOR_NAMES:
            if sensor in key:
                return sensor
        if "temp" in key:
            return "temperature"
        if "soil" in key or "moist" in key:
            return "soil_moisture"
        return key

    def get_last_data(self, feed_key: str, auto_create: bool = True, group_key: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Dict ``{id, value, created_at, source, ...}`` mà collector đọc bằng ``.get``; None nếu chưa có dữ liệu hợp lệ."""
        sensor = self._feed_to_sensor_type(feed_key)
        try:
            point = self.repository.get_latest(self.greenhouse_id, self.zone_id, sensor)
        except Exception:
            logger.exception("Failed to read latest sensor data from Redis")
            return None
        if point is None or point.quality != "valid" or point.value is None:
            return None
        return {
            "id": point.message_id,
            "value": str(point.value),
            "value_numeric": point.value,
            "created_at": point.event_time.isoformat(),
            "source": point.source,
            "status": point.status,
            "quality": point.quality,
            "scope": "greenhouse" if point.zone_id is None else "zone",
        }

    def get_data(self, feed_key: str, limit: int = 1, *args, **kwargs) -> List[Dict[str, Any]]:
        reading = self.get_last_data(feed_key)
        return [reading] if reading is not None and limit > 0 else []

    def _command_service(self):
        if self._command_service_provider is not None:
            return self._command_service_provider()
        from src.infrastructure import get_service_factory
        return get_service_factory().create_pump_command_service()

    def _send(self, action: str, duration_s: Optional[int] = None, actor: str = "user",
              audit_source: Optional[str] = None, audit_user_id: Optional[str] = None) -> bool:
        if action == "on" and duration_s is None:
            duration_s = self.default_duration_s
        kwargs: Dict[str, Any] = {}
        if audit_source is not None:
            kwargs["audit_source"] = audit_source
        if audit_user_id is not None:
            kwargs["audit_user_id"] = audit_user_id
        try:
            result = self._command_service().send(self.greenhouse_id, self.zone_id, action, duration_s, actor, **kwargs)
        except Exception as exc:  # noqa: BLE001 - Kafka/Redis lỗi, lệnh sai, zone đang do actor ưu tiên cao hơn giữ
            self.last_error = f"Lệnh bơm {action} không được gửi: {exc}"
            logger.warning("Không gửi được lệnh bơm %s cho %s/%s (actor %s): %s", action, self.greenhouse_id,
                           self.zone_id, actor, exc)
            return False
        self.last_error = None
        logger.info("Lệnh bơm %s (actor %s) đã vào hàng đợi: %s", action, actor, result["command_id"])
        return True

    def publish(self, feed_key: str, value: Any, *args, **kwargs) -> bool:
        action = {"on": "on", "1": "on", "true": "on", "off": "off", "0": "off", "false": "off"}.get(str(value).lower())
        if action is None:
            logger.warning("Giá trị lệnh bơm không hợp lệ: %r", value)
            return False
        return self._send(
            action,
            kwargs.get("duration_s"),
            kwargs.get("actor", "user"),
            audit_source=kwargs.get("audit_source"),
            audit_user_id=kwargs.get("audit_user_id"),
        )

    def turn_actuator_on(self, feed_key: str = "water_pump", *args, **kwargs) -> bool:
        return self._send(
            "on",
            kwargs.get("duration_s"),
            kwargs.get("actor", "user"),
            audit_source=kwargs.get("audit_source"),
            audit_user_id=kwargs.get("audit_user_id"),
        )

    def turn_actuator_off(self, feed_key: str = "water_pump", *args, **kwargs) -> bool:
        return self._send(
            "off",
            actor=kwargs.get("actor", "user"),
            audit_source=kwargs.get("audit_source"),
            audit_user_id=kwargs.get("audit_user_id"),
        )

    def get_actuator_state(self, feed_key: str = "water_pump", *args, **kwargs) -> Optional[bool]:
        try:
            state = self.repository.get_pump_state(self.greenhouse_id, self.zone_id)
        except Exception:
            logger.exception("Failed to read observed pump state from Redis")
            return None
        return {"on": True, "off": False}.get(state)
