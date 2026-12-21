"""Adapter chỉ đọc cho Audit Log Redis và số đo Cassandra phục vụ phân tích tưới."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from redis import RedisError

from config.sensor_catalog import SENSOR_CATALOG
from src.core.irrigation_analytics import (
    MAX_READING_RANGE_DAYS,
    PRE_WINDOW_S,
    POST_DELAY_S,
    POST_WINDOW_S,
    RAW_RETENTION_DAYS,
    build_weekly_report,
    parse_moment,
    week_bounds,
)
from src.core.ports import DependencyUnavailable

from .pump_audit import AUDIT_RUN_IDX, AUDIT_RUN_PREFIX

RUN_BATCH_SIZE = 200
MAX_SCAN_RUNS = 5000
READING_BATCH_SIZE = 2000
MERGE_GAP_S = 60


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return "" if value is None else str(value)


def _integer(value: Any) -> Optional[int]:
    text = _text(value)
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _decode_run(raw: Mapping[Any, Any]) -> Dict[str, Any]:
    row = {_text(key): _text(value) for key, value in raw.items()}
    return {
        "run_id": row.get("run_id") or "",
        "greenhouse_id": row.get("greenhouse_id") or "",
        "zone_id": row.get("zone_id") or "",
        "status": row.get("status") or "unknown_duration",
        "start_uncertain": row.get("start_uncertain") == "1",
        "started_at": row.get("started_at") or None,
        "first_seen_at": row.get("first_seen_at") or None,
        "stopped_at": row.get("stopped_at") or None,
        "actual_duration_s": _integer(row.get("actual_duration_s")),
        "start_source": row.get("start_source") or None,
        "stop_reason": row.get("stop_reason") or None,
    }


class IrrigationAnalyticsAdapter:
    def __init__(
        self,
        redis,
        readings,
        daily_stats,
        clock: Callable[[], datetime] = utc_now,
        run_batch_size: int = RUN_BATCH_SIZE,
        max_scan_runs: int = MAX_SCAN_RUNS,
    ):
        self.redis = redis
        self.readings = readings
        self.daily_stats = daily_stats
        self.clock = clock
        self.run_batch_size = max(1, min(RUN_BATCH_SIZE, int(run_batch_size)))
        self.max_scan_runs = max(1, int(max_scan_runs))

    def _scan_runs(
        self,
        start: datetime,
        end: datetime,
        gh: Optional[str] = None,
        zone: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        if start.tzinfo is None or end.tzinfo is None or end <= start:
            raise ValueError("Khoảng đọc lần chạy phải hữu hạn và có timezone")
        moment = now or self.clock()
        max_ms = int(end.timestamp() * 1000) - 1
        offset = 0
        scanned = 0
        truncated = False
        found: Dict[str, Dict[str, Any]] = {}
        while True:
            remaining = self.max_scan_runs - scanned
            if remaining <= 0:
                truncated = True
                break
            batch_num = min(self.run_batch_size, remaining)
            pairs = self.redis.zrevrangebyscore(
                AUDIT_RUN_IDX,
                max_ms,
                "-inf",
                start=offset,
                num=batch_num,
                withscores=True,
            ) or []
            if not pairs:
                break
            scanned += len(pairs)
            offset += len(pairs)
            run_ids = [_text(member) for member, _score in pairs]
            pipe = self.redis.pipeline(transaction=False)
            for run_id in run_ids:
                pipe.hgetall(f"{AUDIT_RUN_PREFIX}{run_id}")
            hashes = pipe.execute() or []
            for run_id, raw in zip(run_ids, hashes):
                if not raw:
                    continue
                run = _decode_run(raw)
                if not run["run_id"]:
                    run["run_id"] = run_id
                if gh and run["greenhouse_id"] != gh:
                    continue
                if zone and run["zone_id"] != zone:
                    continue
                started = parse_moment(run["started_at"])
                stopped = parse_moment(run["stopped_at"])
                first_seen = parse_moment(run["first_seen_at"])
                effective_start = started or first_seen
                if effective_start is None or effective_start >= end:
                    continue
                effective_stop = stopped or moment
                if effective_stop < start:
                    continue
                found[run["run_id"]] = run
            if len(pairs) < batch_num:
                break
            if scanned >= self.max_scan_runs:
                probe = self.redis.zrevrangebyscore(
                    AUDIT_RUN_IDX,
                    max_ms,
                    "-inf",
                    start=offset,
                    num=1,
                    withscores=True,
                ) or []
                if probe:
                    truncated = True
                break
        runs = sorted(found.values(), key=lambda row: row.get("started_at") or row.get("first_seen_at") or "", reverse=True)
        return runs, truncated

    def read_runs(
        self,
        start: datetime,
        end: datetime,
        gh: Optional[str] = None,
        zone: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        runs, _truncated = self._scan_runs(start, end, gh, zone, now)
        return runs

    def _read_daily_stats(
        self,
        greenhouse_ids: Sequence[str],
        zone: Optional[str],
        from_day: date,
        to_day: date,
    ) -> List[Dict[str, Any]]:
        rows = []
        for gh in greenhouse_ids:
            for row in self.daily_stats.query(gh, "water_flow", from_day, to_day, zone):
                rows.append({**row, "greenhouse_id": gh})
        return rows

    @staticmethod
    def _merge_windows(windows: Iterable[Tuple[datetime, datetime]]) -> List[Tuple[datetime, datetime]]:
        merged: List[List[datetime]] = []
        for start, end in sorted(windows):
            if start >= end:
                continue
            if merged and start <= merged[-1][1] + timedelta(seconds=MERGE_GAP_S):
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        return [(row[0], row[1]) for row in merged]

    def _query_window(self, gh: str, zone: str, sensor_type: str, start: datetime, end: datetime) -> List[Any]:
        points = []
        chunk_start = start
        while chunk_start < end:
            chunk_end = min(end, chunk_start + timedelta(days=MAX_READING_RANGE_DAYS))
            cursor = None
            while True:
                page = self.readings.query_readings(
                    gh,
                    zone,
                    sensor_type,
                    chunk_start,
                    chunk_end,
                    limit=READING_BATCH_SIZE,
                    cursor=cursor,
                )
                points.extend(page.points)
                cursor = page.next_cursor
                if not cursor:
                    break
            chunk_start = chunk_end
        return points

    def _read_measurement_windows(
        self,
        runs: Sequence[Mapping[str, Any]],
        now: datetime,
    ) -> Dict[Tuple[str, str, str], List[Any]]:
        windows: Dict[Tuple[str, str, str], List[Tuple[datetime, datetime]]] = {}
        flow_period = int(next(row["period_s"] for row in SENSOR_CATALOG["sensors"] if row["sensor_type"] == "water_flow"))
        for run in runs:
            if run.get("status") != "completed" or run.get("start_uncertain"):
                continue
            start = parse_moment(run.get("started_at"))
            stop = parse_moment(run.get("stopped_at"))
            if start is None or stop is None or stop <= start:
                continue
            gh = str(run.get("greenhouse_id") or "")
            zone = str(run.get("zone_id") or "")
            windows.setdefault((gh, zone, "water_flow"), []).append((start - timedelta(seconds=flow_period), stop))
            windows.setdefault((gh, zone, "soil_moisture"), []).extend([
                (start - timedelta(seconds=PRE_WINDOW_S), start),
                (stop + timedelta(seconds=POST_DELAY_S), stop + timedelta(seconds=POST_DELAY_S + POST_WINDOW_S)),
            ])

        cutoff = now - timedelta(days=RAW_RETENTION_DAYS)
        output: Dict[Tuple[str, str, str], List[Any]] = {}
        for (gh, zone, sensor_type), ranges in windows.items():
            points = []
            for start, end in self._merge_windows(ranges):
                start = max(start, cutoff)
                end = min(end, now)
                if start < end:
                    points.extend(self._query_window(gh, zone, sensor_type, start, end))
            output[(gh, zone, sensor_type)] = points
        return output

    def build_report(self, week_start: date, gh: Optional[str] = None, zone: Optional[str] = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        now = self.clock()
        if now.tzinfo is None:
            raise ValueError("clock phải có timezone")
        now = now.astimezone(timezone.utc)
        tz_name = SENSOR_CATALOG["topology"]["timezone"]
        start, end = week_bounds(week_start, tz_name)
        read_start = start - timedelta(days=7, minutes=10)
        read_end = end + timedelta(minutes=10)
        errors: Dict[str, str] = {}
        audit_truncated = False
        try:
            runs, audit_truncated = self._scan_runs(read_start, read_end, gh, zone, now)
        except Exception as exc:  # noqa: BLE001 - giữ phần thống kê ngày khi Redis lỗi
            if not isinstance(exc, (DependencyUnavailable, RedisError, RuntimeError)):
                raise
            runs = []
            errors["audit"] = f"Redis/Audit Log không sẵn sàng: {exc}"

        topology = SENSOR_CATALOG["topology"]
        greenhouse_ids = [gh] if gh else [f"gh{number:02d}" for number in range(1, int(topology["greenhouses"]) + 1)]
        from_day = week_start - timedelta(days=7)
        to_day = week_start + timedelta(days=6)
        try:
            stats = self._read_daily_stats(greenhouse_ids, zone, from_day, to_day)
        except Exception as exc:  # noqa: BLE001 - nguồn chi tiết vẫn có thể dùng được
            if not isinstance(exc, (DependencyUnavailable, RedisError, RuntimeError)):
                raise
            stats = []
            errors["daily_stats"] = f"Cassandra/thống kê ngày không sẵn sàng: {exc}"
        try:
            readings = self._read_measurement_windows(runs, now)
        except Exception as exc:  # noqa: BLE001 - giữ tổng hợp ngày khi dữ liệu thô lỗi
            if not isinstance(exc, (DependencyUnavailable, RedisError, RuntimeError)):
                raise
            readings = {}
            errors["readings"] = f"Cassandra/số đo chi tiết không sẵn sàng: {exc}"
        return build_weekly_report(
            runs, readings, stats, week_start, now, tz_name, gh, zone, errors, audit_truncated=audit_truncated,
        )
