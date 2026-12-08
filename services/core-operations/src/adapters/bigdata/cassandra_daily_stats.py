"""Đọc thống kê theo ngày (batch B1, ADR-0005) từ `iot.sensor_daily_stats`.

Partition `(greenhouse_id, sensor_type)`, clustering `(day DESC, zone_id)`; `day` là ngày địa phương theo
topology.timezone. Một truy vấn đúng partition với khoảng ngày (tối đa 90 ngày × vài zone): không cần phân trang.
Cảm biến scope nhà kính lưu `zone_id = '_greenhouse'` và trả ra `zone_id = None` (ADR-0002).
"""
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from src.core.ports import DependencyUnavailable

logger = logging.getLogger(__name__)

MAX_DAYS = 90


def _day(value: Any) -> date:
    """Driver trả `cassandra.util.Date`; `.date()` đổi ra datetime.date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return value.date()


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    value = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def check_days(from_day: date, to_day: date) -> None:
    if to_day < from_day:
        raise ValueError("to phải cùng ngày hoặc sau from")
    if (to_day - from_day) >= timedelta(days=MAX_DAYS):
        raise ValueError(f"from–to tối đa {MAX_DAYS} ngày")


class CassandraDailyStatsRepository:
    def __init__(self, session_provider: Callable[[], Any], greenhouse_scope_sensors: Iterable[str],
                 greenhouse_scope_key: str = "_greenhouse", keyspace: str = "iot"):
        self._session_provider = session_provider
        self.greenhouse_scope_sensors = frozenset(greenhouse_scope_sensors)
        self.greenhouse_scope_key = greenhouse_scope_key
        self._cql = (
            "SELECT day, zone_id, avg_value, min_value, max_value, p95_value, stddev_value, count, expected_count, "
            "pct_in_range, completeness, first_event, last_event, is_partial, computed_at "
            f"FROM {keyspace}.sensor_daily_stats WHERE greenhouse_id = ? AND sensor_type = ? AND day >= ? AND day <= ?")
        self._prepared = None
        self._prepared_for = None  # session đã prepare `_prepared`

    def query(self, greenhouse_id: str, sensor_type: str, from_day: date, to_day: date,
              zone_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Dòng trong [from_day, to_day] (tính cả hai đầu), mới nhất trước rồi theo zone."""
        check_days(from_day, to_day)
        wanted = None if sensor_type in self.greenhouse_scope_sensors or not zone_id else zone_id
        try:
            session = self._session_provider()
            if self._prepared is None or self._prepared_for is not session:  # factory có thể đã tạo session mới
                self._prepared, self._prepared_for = session.prepare(self._cql), session
            rows = list(session.execute(self._prepared.bind((greenhouse_id, sensor_type, from_day, to_day))))
        except DependencyUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - NoHostAvailable, timeout...
            logger.warning("Truy vấn sensor_daily_stats lỗi: %s", exc)
            raise DependencyUnavailable(f"Cassandra không trả lời: {exc}") from exc
        stats = []
        for r in rows:
            if wanted and r["zone_id"] != wanted:
                continue
            stats.append({
                "day": _day(r["day"]).isoformat(),
                "zone_id": None if r["zone_id"] == self.greenhouse_scope_key else r["zone_id"],
                "count": r.get("count") or 0, "expected_count": r.get("expected_count") or 0,
                "completeness": r.get("completeness"),
                "avg": r.get("avg_value"), "min": r.get("min_value"), "max": r.get("max_value"),
                "p95": r.get("p95_value"), "stddev": r.get("stddev_value"), "pct_in_range": r.get("pct_in_range"),
                "first_event": _iso(r.get("first_event")), "last_event": _iso(r.get("last_event")),
                "is_partial": bool(r.get("is_partial")), "computed_at": _iso(r.get("computed_at")),
            })
        return stats
