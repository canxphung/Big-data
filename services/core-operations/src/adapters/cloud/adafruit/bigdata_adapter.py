"""SensorSource + ActuatorGateway cho zone chính khi chạy Big Data (không Adafruit).

Chỉ phơi bày trạng thái *đã quan sát* trong Redis. Lệnh điều khiển bị từ chối cho
tới khi có pipeline command/ACK (A04-07); không ghi trạng thái giả.
"""
import logging
import os
from typing import Any, Callable, Dict, List, Optional

from src.adapters.bigdata.redis_latest_repository import RedisLatestRepository

logger = logging.getLogger(__name__)


class BigDataAdafruitAdapter:
    # Tên dài/cụ thể trước để "soil_temperature" không bị khớp thành "temperature".
    SENSOR_NAMES = ("soil_temperature", "soil_moisture", "soil_ph", "soil_ec", "water_level", "water_flow",
                    "temperature", "humidity", "light", "co2")

    def __init__(
        self,
        repository: Optional[RedisLatestRepository] = None,
        greenhouse_id: Optional[str] = None,
        zone_id: Optional[str] = None,
    ):
        if repository is None:
            from src.infrastructure.database.connections import get_redis_client
            repository = RedisLatestRepository(lambda: get_redis_client().redis)
        self.repository = repository
        self.greenhouse_id = greenhouse_id or os.getenv("PRIMARY_GREENHOUSE_ID", "gh01")
        self.zone_id = zone_id or os.getenv("PRIMARY_ZONE_ID", "z1")
        self.mqtt_connected = False
        self.mqtt_running = False
        self.message_handlers: Dict[str, Callable] = {}

    def start_mqtt(self):
        # There is no subscription in this adapter.
        logger.info("Big Data adapter uses Redis polling; MQTT is not connected")

    def stop_mqtt(self):
        self.mqtt_running = False

    def initialize_feeds(self, feed_configs=None):
        logger.info("Big Data source: không tạo feed cloud")

    def check_connection(self) -> bool:
        try:
            return bool(self.repository.ping())
        except Exception:
            return False

    def register_feed_handler(self, feed_key, handler, *args, **kwargs):
        self.message_handlers[feed_key] = handler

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
        """Dict cùng shape với AdafruitIOClient (collector đọc bằng ``.get``); None nếu chưa có dữ liệu hợp lệ."""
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

    def publish(self, feed_key: str, value: Any, *args, **kwargs) -> bool:
        logger.warning("Big Data command publishing is not implemented")
        return False

    def turn_actuator_on(self, feed_key: str = "water_pump", *args, **kwargs) -> bool:
        return self.publish(feed_key, "on")

    def turn_actuator_off(self, feed_key: str = "water_pump", *args, **kwargs) -> bool:
        return self.publish(feed_key, "off")

    def get_actuator_state(self, feed_key: str = "water_pump", *args, **kwargs) -> Optional[bool]:
        try:
            state = self.repository.get_pump_state(self.greenhouse_id, self.zone_id)
        except Exception:
            logger.exception("Failed to read observed pump state from Redis")
            return None
        return {"on": True, "off": False}.get(state)
