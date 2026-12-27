"""TimeSeriesRepository: giá trị *mới nhất* từ Redis theo packages/contracts/redis_keys.json, lịch sử
qua repository Cassandra được truyền vào (``readings``).

Không có repository lịch sử thì ``query_readings`` kiểm tra tham số rồi báo ``DependencyUnavailable``,
thay vì trả dữ liệu rỗng như thể không có điểm đo.
"""
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, Optional

from src.core.ports import DependencyUnavailable, ReadingsPage, SensorPoint

logger = logging.getLogger(__name__)

MAX_PAGE_LIMIT = 2000
GREENHOUSE_SCOPE_SENSORS = frozenset({"water_level"})


# SCAN mặc định xem ~10 key mỗi lượt đi về. Redis cloud cách ~30 ms, vài nghìn key (cmd:*, audit:*) thành hàng trăm lượt:
# GET /zones đo được 13 s. 1000 key mỗi lượt vẫn là lệnh ngắn với Redis.
ACTIVE_ZONES_SCAN_COUNT = 1000


def latest_key(greenhouse_id: str, zone_id: Optional[str], sensor_type: str) -> str:
    """Key hash latest theo contract; water_level là scope nhà kính, không có zone."""
    if sensor_type in GREENHOUSE_SCOPE_SENSORS:
        return f"gh:{greenhouse_id}:water_level:latest"
    if not zone_id:
        raise ValueError(f"sensor_type '{sensor_type}' cần zone_id")
    return f"gh:{greenhouse_id}:z:{zone_id}:latest:{sensor_type}"


def pump_state_key(greenhouse_id: str, zone_id: str) -> str:
    return f"gh:{greenhouse_id}:z:{zone_id}:actuator:pump:state"


def _text(value: Any) -> Optional[str]:
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    return value


def parse_utc(value: Optional[str]) -> Optional[datetime]:
    """ISO-8601 → datetime có timezone UTC; chuỗi hỏng/không timezone → None."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


class RedisLatestRepository:
    """Đọc latest hash; ``redis_provider`` trả client Redis thô (inject được trong test)."""

    def __init__(self, redis_provider: Callable[[], Any], readings=None):
        self._redis_provider = redis_provider
        self._readings = readings  # CassandraReadingsRepository hoặc None

    def _hash(self, key: str) -> Dict[str, Any]:
        return self._decode(self._redis_provider().hgetall(key))

    @staticmethod
    def _decode(raw: Any) -> Dict[str, Any]:
        return {_text(k): _text(v) for k, v in (raw or {}).items()}

    def ping(self) -> bool:
        return bool(self._redis_provider().ping())

    def get_latest(self, greenhouse_id: str, zone_id: Optional[str], sensor_type: str) -> Optional[SensorPoint]:
        return self._point(greenhouse_id, zone_id, sensor_type,
                           self._hash(latest_key(greenhouse_id, zone_id, sensor_type)))

    def get_latest_many(self, greenhouse_id: str, zone_id: Optional[str],
                        sensor_types: Iterable[str]) -> Dict[str, Optional[SensorPoint]]:
        """Một pipeline cho mọi cảm biến: Redis ở xa thì 10 HGETALL tuần tự là 10 lượt đi về."""
        sensors = list(sensor_types)
        pipe = self._redis_provider().pipeline(transaction=False)
        for sensor in sensors:
            pipe.hgetall(latest_key(greenhouse_id, zone_id, sensor))
        return {sensor: self._point(greenhouse_id, zone_id, sensor, self._decode(raw))
                for sensor, raw in zip(sensors, pipe.execute())}

    @staticmethod
    def _point(greenhouse_id: str, zone_id: Optional[str], sensor_type: str,
               fields: Dict[str, Any]) -> Optional[SensorPoint]:
        event_time = parse_utc(fields.get("event_time"))
        if event_time is None:
            return None
        try:
            value = float(fields["value"]) if fields.get("value") not in (None, "") else None
        except ValueError:
            value = None
        return SensorPoint(
            greenhouse_id=greenhouse_id,
            zone_id=None if sensor_type in GREENHOUSE_SCOPE_SENSORS else zone_id,
            sensor_type=sensor_type,
            value=value,
            unit=fields.get("unit"),
            event_time=event_time,
            status=fields.get("status") or "unknown",
            quality=fields.get("quality") or "invalid",
            source=fields.get("source"),
            message_id=fields.get("message_id"),
            served_at=parse_utc(fields.get("served_at")),
        )

    def get_pump_state(self, greenhouse_id: str, zone_id: str) -> Optional[str]:
        """Trạng thái do thiết bị xác nhận (on|off|rejected|expired|failed) hoặc None."""
        return self._hash(pump_state_key(greenhouse_id, zone_id)).get("state")

    def query_readings(self, greenhouse_id, zone_id, sensor_type, start, end, limit=500, cursor=None) -> ReadingsPage:
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start/end phải có timezone")
        if end <= start:
            raise ValueError("end phải sau start")
        if not 1 <= limit <= MAX_PAGE_LIMIT:
            raise ValueError(f"limit phải trong [1, {MAX_PAGE_LIMIT}]")
        if self._readings is not None:
            return self._readings.query_readings(greenhouse_id, zone_id, sensor_type, start, end, limit, cursor)
        latest_key(greenhouse_id, zone_id, sensor_type)  # kiểm tra scope/zone
        raise DependencyUnavailable("Truy vấn lịch sử cần Cassandra (CASSANDRA_HOST)")
