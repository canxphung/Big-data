"""Đọc aggregate 1 phút (Spark Q3) và cảnh báo (Spark Q4) từ Cassandra, có phân trang (xem `cassandra_paging`).

- `iot.sensor_agg_1m`: partition `(greenhouse_id, sensor_type, day)`, clustering `(window_start DESC, zone_id)`. Lọc
  zone làm ở ứng dụng (mỗi nhà kính vài zone mỗi phút). Q3 chỉ ghi cửa sổ đã chốt (ADR-0004).
- `iot.alerts`: partition `(greenhouse_id, day)`, clustering `(event_time DESC, alert_id)`, với `event_time` là lúc
  episode bắt đầu. Lọc severity/rule/trạng thái làm ở ứng dụng; khoảng thời gian áp dụng cho lúc bắt đầu.

Cảm biến scope nhà kính lưu `zone_id = '_greenhouse'` và trả ra `zone_id = None` (ADR-0002).
"""
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from .cassandra_paging import DayPager, check_range, fingerprint, utc

MAX_PAGE_LIMIT = 2000
MAX_RANGE = timedelta(days=31)
PARALLEL_DAYS = 8  # khoảng 7 ngày của web chạm tối đa 8 ngày UTC: hỏi hết trong một lượt đi về
ALERT_STATUSES = ("all", "active", "resolved")
SEVERITIES = ("warning", "critical")
RULES = ("threshold", "out_of_range", "stuck_sensor", "device_silent", "pump_no_flow", "leak")


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return utc(value).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _minutes(lower: datetime, upper: datetime) -> int:
    """Số mốc đầu phút nhiều nhất trong [lower, upper)."""
    return int(-(-(upper - lower).total_seconds() // 60))


class CassandraAggregatesRepository:
    def __init__(self, session_provider: Callable[[], Any], greenhouse_scope_sensors: Iterable[str],
                 greenhouse_scope_key: str = "_greenhouse", keyspace: str = "iot"):
        self.greenhouse_scope_sensors = frozenset(greenhouse_scope_sensors)
        self.greenhouse_scope_key = greenhouse_scope_key
        self._pager = DayPager(session_provider, (
            "SELECT window_start, zone_id, window_end, avg_value, min_value, max_value, stddev_value, count, is_final "
            f"FROM {keyspace}.sensor_agg_1m WHERE greenhouse_id = ? AND sensor_type = ? AND day = ? "
            "AND window_start >= ? AND window_start < ?"))

    def query(self, greenhouse_id: str, sensor_type: str, start: datetime, end: datetime, zone_id: Optional[str] = None,
              limit: int = 500, cursor: Optional[str] = None) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        start, end = check_range(start, end, MAX_RANGE, limit, MAX_PAGE_LIMIT)
        greenhouse_scope = sensor_type in self.greenhouse_scope_sensors
        wanted = None if greenhouse_scope or not zone_id else zone_id  # scope nhà kính: zone bị bỏ qua
        print_ = fingerprint("aggregates", greenhouse_id, sensor_type, wanted, start.isoformat(), end.isoformat())
        keep = (lambda row: row["zone_id"] == wanted) if wanted else None
        # Một zone (hoặc cảm biến cấp nhà kính) có đúng một dòng mỗi phút nên biết trước số dòng tối đa.
        max_kept = _minutes if greenhouse_scope or wanted else None
        rows, next_cursor = self._pager.page((greenhouse_id, sensor_type), start, end, limit, cursor, print_, keep,
                                             parallel_days=PARALLEL_DAYS if max_kept else 1, max_kept=max_kept)
        items = [{
            "window_start": _iso(r["window_start"]), "window_end": _iso(r.get("window_end")),
            "zone_id": None if r["zone_id"] == self.greenhouse_scope_key else r["zone_id"],
            "avg": r.get("avg_value"), "min": r.get("min_value"), "max": r.get("max_value"),
            "stddev": r.get("stddev_value"), "count": r.get("count"), "is_final": bool(r.get("is_final")),
        } for r in rows]
        return items, next_cursor


class CassandraAlertsRepository:
    def __init__(self, session_provider: Callable[[], Any], greenhouse_scope_key: str = "_greenhouse",
                 keyspace: str = "iot"):
        self.greenhouse_scope_key = greenhouse_scope_key
        self._pager = DayPager(session_provider, (
            "SELECT event_time, alert_id, zone_id, device_id, sensor_type, rule, severity, value, threshold, message, "
            f"resolved, resolved_at FROM {keyspace}.alerts WHERE greenhouse_id = ? AND day = ? "
            "AND event_time >= ? AND event_time < ?"))

    def query(self, greenhouse_id: str, start: datetime, end: datetime, severity: Optional[str] = None,
              rule: Optional[str] = None, status: str = "all", limit: int = 100,
              cursor: Optional[str] = None) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        start, end = check_range(start, end, MAX_RANGE, limit, MAX_PAGE_LIMIT)
        if severity is not None and severity not in SEVERITIES:
            raise ValueError(f"severity phải là một trong {', '.join(SEVERITIES)}")
        if rule is not None and rule not in RULES:
            raise ValueError(f"rule phải là một trong {', '.join(RULES)}")
        if status not in ALERT_STATUSES:
            raise ValueError(f"status phải là một trong {', '.join(ALERT_STATUSES)}")

        def keep(row: Dict[str, Any]) -> bool:
            if severity and row.get("severity") != severity:
                return False
            if rule and row.get("rule") != rule:
                return False
            if status == "active" and row.get("resolved"):
                return False
            if status == "resolved" and not row.get("resolved"):
                return False
            return True

        print_ = fingerprint("alerts", greenhouse_id, severity, rule, status, start.isoformat(), end.isoformat())
        rows, next_cursor = self._pager.page((greenhouse_id,), start, end, limit, cursor, print_, keep,
                                             parallel_days=PARALLEL_DAYS)
        alerts = [{
            "alert_id": r["alert_id"], "started_at": _iso(r["event_time"]),
            "zone_id": None if r.get("zone_id") == self.greenhouse_scope_key else r.get("zone_id"),
            "device_id": r.get("device_id"), "sensor_type": r.get("sensor_type"), "rule": r.get("rule"),
            "severity": r.get("severity"), "value": r.get("value"), "threshold": r.get("threshold"),
            "message": r.get("message"), "resolved": bool(r.get("resolved")), "resolved_at": _iso(r.get("resolved_at")),
        } for r in rows]
        return alerts, next_cursor
