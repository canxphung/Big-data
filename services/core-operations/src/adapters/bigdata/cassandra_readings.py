"""`TimeSeriesRepository.query_readings` trên Cassandra `iot.sensor_readings` (Spark Q2 ghi, ADR-0002).

Mỗi `(greenhouse_id, zone_id, sensor_type, day)` là một partition, sắp `event_time` giảm dần. Một trang đi
từ ngày mới nhất trong khoảng, lùi dần về trước; mỗi ngày là một truy vấn đúng khóa phân vùng, không
`ALLOW FILTERING`. Kết quả mới nhất trước.

Cursor là chuỗi mờ (base64 JSON): ngày đang đọc dở, paging state của driver, và dấu vân tay của tham số.
Dùng cursor cho một truy vấn khác (zone, sensor, khoảng thời gian khác) bị từ chối (`ValueError`), vì
paging state chỉ có nghĩa với đúng câu truy vấn đã tạo ra nó.

Cảm biến scope nhà kính lưu `zone_id = '_greenhouse'`; tham số zone bị bỏ qua và điểm trả về có
`zone_id = None` (ADR-0002, mục 6).
"""
import base64
import binascii
import hashlib
import json
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from src.core.ports import DependencyUnavailable, ReadingsPage, SensorPoint

logger = logging.getLogger(__name__)

MAX_PAGE_LIMIT = 2000
MAX_RANGE = timedelta(days=7)  # dữ liệu dài hơn đọc qua aggregates/daily-stats
MAX_QUERIES_PER_PAGE = 64  # chặn vòng lặp nếu driver trả trang rỗng liên tiếp

COLUMNS = ("event_time", "message_id", "value", "unit", "status", "quality", "source", "seq")


def _utc(value: datetime) -> datetime:
    """Driver trả timestamp naive theo UTC."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class CassandraReadingsRepository:
    def __init__(self, session_provider: Callable[[], Any], greenhouse_scope_sensors: Iterable[str],
                 greenhouse_scope_key: str = "_greenhouse", keyspace: str = "iot", table: str = "sensor_readings"):
        self._session_provider = session_provider
        self.greenhouse_scope_sensors = frozenset(greenhouse_scope_sensors)
        self.greenhouse_scope_key = greenhouse_scope_key
        self._cql = (f"SELECT {', '.join(COLUMNS)} FROM {keyspace}.{table} WHERE greenhouse_id = ? AND zone_id = ? "
                     "AND sensor_type = ? AND day = ? AND event_time >= ? AND event_time < ?")
        self._prepared = None

    # --- cursor ---------------------------------------------------------------------------

    @staticmethod
    def _fingerprint(*parts: str) -> str:
        return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]

    @staticmethod
    def _encode_cursor(day: date, paging_state: Optional[bytes], fingerprint: str) -> str:
        doc = {"d": day.isoformat(), "p": base64.b64encode(paging_state).decode() if paging_state else None,
               "f": fingerprint}
        return base64.urlsafe_b64encode(json.dumps(doc, separators=(",", ":")).encode()).decode()

    @staticmethod
    def _decode_cursor(cursor: str, fingerprint: str) -> Tuple[date, Optional[bytes]]:
        try:
            doc = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            day = date.fromisoformat(doc["d"])
            paging_state = base64.b64decode(doc["p"]) if doc.get("p") else None
        except (ValueError, KeyError, TypeError, binascii.Error) as exc:
            raise ValueError("cursor không hợp lệ") from exc
        if doc.get("f") != fingerprint:
            raise ValueError("cursor thuộc một truy vấn khác (gh/zone/sensor_type/from/to phải giữ nguyên)")
        return day, paging_state

    # --- truy vấn ---------------------------------------------------------------------------

    def query_readings(self, greenhouse_id: str, zone_id: Optional[str], sensor_type: str, start: datetime,
                       end: datetime, limit: int = 500, cursor: Optional[str] = None) -> ReadingsPage:
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("from/to phải có timezone")
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        if end <= start:
            raise ValueError("to phải sau from")
        if end - start > MAX_RANGE:
            raise ValueError(f"khoảng from–to tối đa {MAX_RANGE.days} ngày")
        if not 1 <= limit <= MAX_PAGE_LIMIT:
            raise ValueError(f"limit phải trong [1, {MAX_PAGE_LIMIT}]")
        greenhouse_scope = sensor_type in self.greenhouse_scope_sensors
        if greenhouse_scope:
            stored_zone = self.greenhouse_scope_key
        elif zone_id:
            stored_zone = zone_id
        else:
            raise ValueError(f"sensor_type '{sensor_type}' cần zone")

        fingerprint = self._fingerprint(greenhouse_id, stored_zone, sensor_type, start.isoformat(), end.isoformat())
        if cursor:
            day, paging_state = self._decode_cursor(cursor, fingerprint)
        else:
            day, paging_state = (end - timedelta(microseconds=1)).date(), None
        first_day = start.date()

        try:
            session = self._session_provider()
            if self._prepared is None:
                self._prepared = session.prepare(self._cql)
            points = []
            for _ in range(MAX_QUERIES_PER_PAGE):
                if day < first_day or len(points) >= limit:
                    break
                day_start = datetime.combine(day, time.min, tzinfo=timezone.utc)
                lower, upper = max(start, day_start), min(end, day_start + timedelta(days=1))
                bound = self._prepared.bind((greenhouse_id, stored_zone, sensor_type, day, lower, upper))
                bound.fetch_size = limit - len(points)
                result = session.execute(bound, paging_state=paging_state)
                points.extend(self._point(greenhouse_id, None if greenhouse_scope else zone_id, sensor_type, row)
                              for row in result.current_rows)
                paging_state = result.paging_state
                if paging_state is None:
                    day -= timedelta(days=1)
        except DependencyUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - NoHostAvailable, timeout...: lỗi phụ thuộc, không phải "không có dữ liệu"
            logger.warning("Truy vấn Cassandra lỗi: %s", exc)
            raise DependencyUnavailable(f"Cassandra không trả lời: {exc}") from exc

        if paging_state is not None:
            next_cursor = self._encode_cursor(day, paging_state, fingerprint)
        elif day >= first_day:
            next_cursor = self._encode_cursor(day, None, fingerprint)
        else:
            next_cursor = None
        return ReadingsPage(points=points, next_cursor=next_cursor)

    @staticmethod
    def _point(greenhouse_id: str, zone_id: Optional[str], sensor_type: str, row: Dict[str, Any]) -> SensorPoint:
        return SensorPoint(
            greenhouse_id=greenhouse_id, zone_id=zone_id, sensor_type=sensor_type,
            value=row.get("value"), unit=row.get("unit"), event_time=_utc(row["event_time"]),
            status=row.get("status") or "unknown", quality=row.get("quality") or "valid",
            source=row.get("source"), message_id=row.get("message_id"),
        )
