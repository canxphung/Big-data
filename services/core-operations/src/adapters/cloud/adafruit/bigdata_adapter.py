"""Compatibility adapter for the primary zone while the Big Data API is developed.

Only observed Redis state is exposed. Commands require the future command/ACK
pipeline and are rejected until that pipeline exists.
"""
import logging
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


class FeedData:
    def __init__(self, value: Any, created_at: str):
        self.value = str(value)
        self.created_at = created_at


class BigDataAdafruitAdapter:
    def __init__(self):
        from src.infrastructure.database.connections import get_redis_client
        self.redis_client = get_redis_client()
        self.mqtt_connected = False
        self.mqtt_running = False
        self.message_handlers: Dict[str, Callable] = {}

    def start_mqtt(self):
        # There is no subscription in this adapter.
        logger.info("Big Data adapter uses Redis polling; MQTT is not connected")

    def stop_mqtt(self):
        self.mqtt_running = False

    def register_feed_handler(self, feed_key, handler, *args, **kwargs):
        self.message_handlers[feed_key] = handler

    @staticmethod
    def _feed_to_sensor_type(feed_key: str) -> str:
        key = (feed_key or "").lower().replace("-", "_")
        for sensor in ("soil_moisture", "temperature", "humidity", "light", "water_flow", "water_level"):
            if sensor in key:
                return sensor
        if "temp" in key:
            return "temperature"
        if "soil" in key or "moist" in key:
            return "soil_moisture"
        return key

    def get_last_data(self, feed_key: str, auto_create: bool = True, group_key: Optional[str] = None) -> Optional[FeedData]:
        sensor = self._feed_to_sensor_type(feed_key)
        key = ("gh:gh01:water_level:latest" if sensor == "water_level"
               else f"gh:gh01:z:z1:latest:{sensor}")
        try:
            data = self.redis_client.redis.hgetall(key)
            if data.get("quality") != "valid" or data.get("value") is None or not data.get("event_time"):
                return None
            return FeedData(data["value"], data["event_time"])
        except Exception:
            logger.exception("Failed to read latest sensor data from Redis")
            return None

    def get_data(self, feed_key: str, limit: int = 1, *args, **kwargs) -> List[FeedData]:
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
            state = self.redis_client.redis.hget("gh:gh01:z:z1:actuator:pump:state", "state")
            if isinstance(state, bytes):
                state = state.decode("utf-8")
            return {"on": True, "off": False}.get(state)
        except Exception:
            logger.exception("Failed to read observed pump state from Redis")
            return None
