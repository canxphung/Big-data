"""Lịch sử tưới theo zone cho trang Lịch tưới, thẻ bơm của trang zone và dịch vụ AI (`GET /control/history`).

Mỗi mục là một lần bơm thật do thiết bị xác nhận (Audit Log `audit:run:*`, cả lệnh tay, lịch, tự động và tự tưới
cục bộ). Lượng nước là tích phân cảm biến lưu lượng `water_flow` trong khoảng bơm chạy, cùng phép tính với báo cáo
hiệu quả tưới; không ước tính từ thời lượng. Thiếu số đo thì `water_liters` là None, đo được một phần thì
`flow_coverage` < `MIN_COVERAGE` và `water_complete` là False (số lít là cận dưới).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from config.sensor_catalog import SENSOR_CATALOG
from src.core.irrigation_analytics import MAX_READING_RANGE_DAYS, MIN_COVERAGE, integrate_flow, iso, parse_moment

from .pump_audit import PumpAuditStore

logger = logging.getLogger(__name__)

FLOW_PERIOD_S = int(next(row["period_s"] for row in SENSOR_CATALOG["sensors"] if row["sensor_type"] == "water_flow"))
READING_BATCH_SIZE = 2000
MAX_HISTORY_DAYS = 90  # bằng AUDIT_RETENTION_DAYS mặc định
MAX_HISTORY_LIMIT = 200


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def run_window(run: Mapping[str, Any], now: datetime) -> Optional[Tuple[datetime, datetime]]:
    """Khoảng bơm chạy có mốc bắt đầu chắc chắn: (bắt đầu, dừng), hoặc (bắt đầu, now) khi đang chạy."""
    if run.get("start_uncertain"):
        return None
    start = parse_moment(run.get("started_at"))
    if start is None:
        return None
    status = run.get("status")
    if status == "completed":
        stop = parse_moment(run.get("stopped_at"))
    elif status == "running":
        stop = now
    else:
        return None
    if stop is None or stop <= start:
        return None
    return start, stop


def summarize_run(
    run: Mapping[str, Any],
    flow_points: List[Any],
    now: datetime,
    readings_available: bool = True,
) -> Dict[str, Any]:
    window = run_window(run, now)
    duration_s: Optional[int] = None
    water: Optional[float] = None
    coverage: Optional[float] = None
    if window is not None:
        start, stop = window
        actual = run.get("actual_duration_s")
        completed = run.get("status") == "completed" and isinstance(actual, int) and not isinstance(actual, bool)
        duration_s = actual if completed else int(round((stop - start).total_seconds()))
        if readings_available:
            flow = integrate_flow(flow_points, start, stop, FLOW_PERIOD_S)
            water, coverage = flow["litres"], flow["coverage"]
    run_id = str(run.get("run_id") or "")
    started_at = run.get("started_at")
    return {
        "id": run_id,
        "run_id": run_id,
        "greenhouse_id": run.get("greenhouse_id") or "",
        "zone_id": run.get("zone_id") or "",
        "status": run.get("status") or "unknown_duration",
        "start_uncertain": bool(run.get("start_uncertain")),
        "started_at": started_at,
        "stopped_at": run.get("stopped_at"),
        "timestamp": started_at or run.get("first_seen_at"),
        "duration_s": duration_s,
        "duration_minutes": None if duration_s is None else round(duration_s / 60, 1),
        "requested_duration_s": run.get("requested_duration_s"),
        "source": run.get("start_source") or "unknown",
        "stop_source": run.get("stop_source"),
        "stop_reason": run.get("stop_reason"),
        "water_liters": None if water is None else round(water, 2),
        "flow_coverage": None if coverage is None else round(coverage, 3),
        "water_complete": water is not None and coverage is not None and coverage >= MIN_COVERAGE,
    }


def summarize_events(events: List[Mapping[str, Any]]) -> Dict[str, Any]:
    measured = [event["water_liters"] for event in events if event.get("water_liters") is not None]
    return {
        "run_count": len(events),
        "total_duration_s": sum(event.get("duration_s") or 0 for event in events),
        "water_liters": round(sum(measured), 2) if measured else None,
        "runs_without_water": len(events) - len(measured),
        "runs_incomplete_water": sum(
            1 for event in events if event.get("water_liters") is not None and not event.get("water_complete")
        ),
    }


class IrrigationHistoryReader:
    def __init__(
        self,
        audit: PumpAuditStore,
        readings_provider: Callable[[], Any],
        clock: Callable[[], datetime] = utc_now,
        max_scan: int = 5000,
    ):
        self.audit = audit
        self.readings_provider = readings_provider
        self.clock = clock
        self.max_scan = max_scan

    @staticmethod
    def _flow_points(readings: Any, gh: str, zone: str, start: datetime, end: datetime) -> List[Any]:
        points: List[Any] = []
        cursor = None
        while True:
            page = readings.query_readings(gh, zone, "water_flow", start, end, limit=READING_BATCH_SIZE, cursor=cursor)
            points.extend(page.points)
            cursor = page.next_cursor
            if not cursor:
                return points

    def read(self, days: int = 7, gh: Optional[str] = None, zone: Optional[str] = None, limit: int = 50) -> Dict[str, Any]:
        now = self.clock().astimezone(timezone.utc)
        runs, truncated = self.audit.recent_runs(
            since=now - timedelta(days=days), until=now, gh=gh, zone=zone, limit=limit, max_scan=self.max_scan,
        )
        windows = {str(run.get("run_id") or ""): run_window(run, now) for run in runs}
        flows: Dict[str, List[Any]] = {}
        readings_error: Optional[str] = None
        readings = None
        if any(window is not None for window in windows.values()):
            try:
                readings = self.readings_provider()
            except Exception as exc:  # noqa: BLE001 - vẫn trả lịch sử khi không đọc được số đo
                readings_error = f"Không đọc được số đo lưu lượng: {exc}"
                logger.warning(readings_error)
        failed_runs = set()
        if readings is not None:
            for run in runs:
                run_id = str(run.get("run_id") or "")
                window = windows.get(run_id)
                if window is None:
                    continue
                start, stop = window
                query_start = max(start - timedelta(seconds=FLOW_PERIOD_S), stop - timedelta(days=MAX_READING_RANGE_DAYS))
                try:
                    flows[run_id] = self._flow_points(readings, run["greenhouse_id"], run["zone_id"], query_start, stop)
                except Exception as exc:  # noqa: BLE001 - lỗi một lần chạy không làm hỏng cả danh sách
                    failed_runs.add(run_id)
                    readings_error = readings_error or f"Không đọc được số đo lưu lượng: {exc}"
                    logger.warning("Không đọc được water_flow cho lần chạy %s: %s", run_id, exc)
        events = [
            summarize_run(
                run,
                flows.get(str(run.get("run_id") or ""), []),
                now,
                readings_available=readings is not None and str(run.get("run_id") or "") not in failed_runs,
            )
            for run in runs
        ]
        return {
            "timestamp": iso(now),
            "filters": {"greenhouse_id": gh, "zone_id": zone, "days": days, "limit": limit},
            "irrigation_events": events,
            "statistics": summarize_events(events),
            "data_quality": {
                "truncated": truncated,
                "readings_error": readings_error,
                "min_flow_coverage": MIN_COVERAGE,
            },
        }
