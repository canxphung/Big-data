"""`TimeSeriesRepository.query_readings` trên Cassandra `iot.sensor_readings` (Spark Q2 ghi, ADR-0002).

Mỗi `(greenhouse_id, zone_id, sensor_type, day)` là một partition, sắp `event_time` giảm dần; đọc theo ngày, mới
nhất trước, có cursor (xem `cassandra_paging`). Cảm biến scope nhà kính lưu `zone_id = '_greenhouse'`; tham số zone
bị bỏ qua và điểm trả về có `zone_id = None` (ADR-0002, mục 6).
"""
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, Optional

from src.core.ports import ReadingsPage, SensorPoint

from .cassandra_paging import DayPager, check_range, fingerprint, utc

MAX_PAGE_LIMIT = 2000
MAX_RANGE = timedelta(days=7)  # dữ liệu dài hơn đọc qua aggregates/daily-stats

COLUMNS = ("event_time", "message_id", "value", "unit", "status", "quality", "source", "seq")


class CassandraReadingsRepository:
    def __init__(self, session_provider: Callable[[], Any], greenhouse_scope_sensors: Iterable[str],
                 greenhouse_scope_key: str = "_greenhouse", keyspace: str = "iot", table: str = "sensor_readings"):
        self.greenhouse_scope_sensors = frozenset(greenhouse_scope_sensors)
        self.greenhouse_scope_key = greenhouse_scope_key
        self._pager = DayPager(session_provider, (
            f"SELECT {', '.join(COLUMNS)} FROM {keyspace}.{table} WHERE greenhouse_id = ? AND zone_id = ? "
            "AND sensor_type = ? AND day = ? AND event_time >= ? AND event_time < ?"))

    def query_readings(self, greenhouse_id: str, zone_id: Optional[str], sensor_type: str, start: datetime,
                       end: datetime, limit: int = 500, cursor: Optional[str] = None) -> ReadingsPage:
        start, end = check_range(start, end, MAX_RANGE, limit, MAX_PAGE_LIMIT)
        greenhouse_scope = sensor_type in self.greenhouse_scope_sensors
        if greenhouse_scope:
            stored_zone = self.greenhouse_scope_key
        elif zone_id:
            stored_zone = zone_id
        else:
            raise ValueError(f"sensor_type '{sensor_type}' cần zone")
        print_ = fingerprint("readings", greenhouse_id, stored_zone, sensor_type, start.isoformat(), end.isoformat())
        rows, next_cursor = self._pager.page((greenhouse_id, stored_zone, sensor_type), start, end, limit, cursor, print_)
        points = [self._point(greenhouse_id, None if greenhouse_scope else zone_id, sensor_type, row) for row in rows]
        return ReadingsPage(points=points, next_cursor=next_cursor)

    @staticmethod
    def _point(greenhouse_id: str, zone_id: Optional[str], sensor_type: str, row: Dict[str, Any]) -> SensorPoint:
        return SensorPoint(
            greenhouse_id=greenhouse_id, zone_id=zone_id, sensor_type=sensor_type,
            value=row.get("value"), unit=row.get("unit"), event_time=utc(row["event_time"]),
            status=row.get("status") or "unknown", quality=row.get("quality") or "valid",
            source=row.get("source"), message_id=row.get("message_id"),
        )
