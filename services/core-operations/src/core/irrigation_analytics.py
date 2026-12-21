"""Phép tính thuần cho báo cáo hiệu quả tưới theo tuần."""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from config.sensor_catalog import SENSOR_CATALOG

PRE_WINDOW_S = 5 * 60
POST_DELAY_S = 5 * 60
POST_WINDOW_S = 5 * 60
MIN_COVERAGE = 0.80
INEFFECTIVE_MIN_LITRES = 10.0
MIN_RANKING_RUNS = 3
RAW_RETENTION_DAYS = 30
MAX_READING_RANGE_DAYS = 7

SENSOR_DEFINITIONS = {row["sensor_type"]: row for row in SENSOR_CATALOG["sensors"]}
TIMEZONE = SENSOR_CATALOG["topology"]["timezone"]


def parse_moment(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(timezone.utc)


def iso(moment: Optional[datetime]) -> Optional[str]:
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def week_bounds(week_start: date, tz_name: str = TIMEZONE) -> Tuple[datetime, datetime]:
    tz = ZoneInfo(tz_name)
    start = datetime.combine(week_start, time.min, tzinfo=tz)
    return start.astimezone(timezone.utc), (start + timedelta(days=7)).astimezone(timezone.utc)


def overlaps(start: datetime, end: datetime, other_start: datetime, other_end: datetime) -> bool:
    return start < other_end and end > other_start


def _field(point: Any, name: str, default: Any = None) -> Any:
    if isinstance(point, Mapping):
        return point.get(name, default)
    return getattr(point, name, default)


def valid_readings(points: Iterable[Any], sensor_type: str) -> List[Dict[str, Any]]:
    definition = SENSOR_DEFINITIONS[sensor_type]
    limits = definition["valid_range"]
    unit = definition["unit"]
    accepted: List[Dict[str, Any]] = []
    seen_messages = set()
    for raw in points:
        moment = parse_moment(_field(raw, "event_time"))
        value = _field(raw, "value")
        quality = str(_field(raw, "quality", "valid") or "valid").lower()
        status = str(_field(raw, "status", "unknown") or "unknown").lower()
        source = str(_field(raw, "source", "") or "").lower()
        point_unit = _field(raw, "unit")
        message_id = _field(raw, "message_id")
        if moment is None or isinstance(value, bool):
            continue
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(numeric) or not limits["min"] <= numeric <= limits["max"]:
            continue
        if quality != "valid" or status in {"invalid", "error"} or source in {"replay", "backfill"}:
            continue
        if point_unit is not None and point_unit != unit:
            continue
        if message_id and message_id in seen_messages:
            continue
        if message_id:
            seen_messages.add(message_id)
        accepted.append({"event_time": moment, "value": numeric, "unit": unit, "message_id": message_id})

    by_time: Dict[datetime, Dict[str, Any]] = {}
    for point in sorted(accepted, key=lambda row: row["event_time"]):
        by_time.setdefault(point["event_time"], point)
    return [by_time[moment] for moment in sorted(by_time)]


def _window(points: Sequence[Dict[str, Any]], start: datetime, end: datetime, period_s: int) -> Dict[str, Any]:
    selected = [point for point in points if start <= point["event_time"] < end]
    if not selected:
        return {"average": None, "coverage": 0.0, "sample_count": 0, "covered_s": 0.0}
    covered = 0.0
    for index, point in enumerate(selected):
        segment_start = point["event_time"]
        segment_end = min(segment_start + timedelta(seconds=period_s), end)
        if index + 1 < len(selected):
            segment_end = min(segment_end, selected[index + 1]["event_time"])
        covered += max(0.0, (segment_end - segment_start).total_seconds())
    duration = max(0.0, (end - start).total_seconds())
    return {
        "average": sum(point["value"] for point in selected) / len(selected),
        "coverage": min(1.0, covered / duration) if duration else 0.0,
        "sample_count": len(selected),
        "covered_s": covered,
    }


def integrate_flow(points: Iterable[Any], start: datetime, end: datetime, period_s: Optional[int] = None) -> Dict[str, Any]:
    period = period_s or SENSOR_DEFINITIONS["water_flow"]["period_s"]
    clean = valid_readings(points, "water_flow")
    candidates = [point for point in clean if start - timedelta(seconds=period) < point["event_time"] < end]
    litres = 0.0
    covered = 0.0
    for index, point in enumerate(candidates):
        point_time = point["event_time"]
        segment_start = max(start, point_time)
        segment_end = min(end, point_time + timedelta(seconds=period))
        if index + 1 < len(candidates):
            segment_end = min(segment_end, candidates[index + 1]["event_time"])
        seconds = max(0.0, (segment_end - segment_start).total_seconds())
        litres += point["value"] * seconds / 60.0
        covered += seconds
    duration = max(0.0, (end - start).total_seconds())
    return {
        "litres": litres if covered > 0 else None,
        "coverage": min(1.0, covered / duration) if duration else 0.0,
        "covered_s": covered,
        "sample_count": sum(1 for point in candidates if start <= point["event_time"] < end),
    }


def observed_litres(row: Mapping[str, Any], period_s: int) -> Optional[float]:
    if not period_s or period_s <= 0:
        return None
    try:
        average = float(row.get("avg"))
        count = int(row.get("count") or 0)
    except (TypeError, ValueError):
        return None
    limits = SENSOR_DEFINITIONS["water_flow"]["valid_range"]
    if not math.isfinite(average) or not limits["min"] <= average <= limits["max"] or count <= 0:
        return None
    return average * count * period_s / 60.0


def _run_anchor(run: Mapping[str, Any]) -> Optional[datetime]:
    return parse_moment(run.get("started_at")) or parse_moment(run.get("first_seen_at"))


def _confirmed(run: Mapping[str, Any]) -> Tuple[bool, Optional[datetime], Optional[datetime], Optional[int], List[str]]:
    start = parse_moment(run.get("started_at"))
    stop = parse_moment(run.get("stopped_at"))
    reasons: List[str] = []
    if run.get("status") != "completed":
        reasons.append("run_not_completed")
    if run.get("start_uncertain") or start is None:
        reasons.append("uncertain_start")
    if stop is None:
        reasons.append("missing_stop")
    duration = None
    if start is not None and stop is not None:
        seconds = (stop - start).total_seconds()
        if seconds <= 0:
            reasons.append("invalid_run_bounds")
        else:
            duration = int(round(seconds))
            actual = run.get("actual_duration_s")
            try:
                if actual is None or isinstance(actual, bool) or abs(int(actual) - duration) > 1:
                    reasons.append("invalid_actual_duration")
            except (TypeError, ValueError):
                reasons.append("invalid_actual_duration")
    return not reasons, start, stop, duration, list(dict.fromkeys(reasons))


def _point_map(readings: Mapping[Any, Iterable[Any]], gh: str, zone: str, sensor_type: str) -> List[Any]:
    if (gh, zone, sensor_type) in readings:
        return list(readings[(gh, zone, sensor_type)])
    nested = readings.get(gh, {}) if isinstance(readings, Mapping) else {}
    if isinstance(nested, Mapping):
        zones = nested.get(zone, {})
        if isinstance(zones, Mapping):
            return list(zones.get(sensor_type, []))
    return []


def analyse_run(
    run: Mapping[str, Any],
    all_runs: Sequence[Mapping[str, Any]],
    readings: Mapping[Any, Iterable[Any]],
    now: datetime,
    raw_cutoff: Optional[datetime] = None,
    readings_unavailable: bool = False,
) -> Dict[str, Any]:
    gh = str(run.get("greenhouse_id") or "")
    zone = str(run.get("zone_id") or "")
    confirmed, start, stop, duration, reasons = _confirmed(run)
    first_seen = parse_moment(run.get("first_seen_at"))
    result: Dict[str, Any] = {
        "run_id": str(run.get("run_id") or ""),
        "greenhouse_id": gh,
        "zone_id": zone,
        "status": run.get("status") or "unknown_duration",
        "start_source": run.get("start_source"),
        "stop_reason": run.get("stop_reason"),
        "started_at": iso(start),
        "first_seen_at": iso(first_seen),
        "stopped_at": iso(stop),
        "actual_duration_s": duration if confirmed else None,
        "confirmed": confirmed,
        "water_litres": None,
        "flow_coverage": None if readings_unavailable else 0.0,
        "before_moisture_pct": None,
        "after_moisture_pct": None,
        "moisture_delta_pp": None,
        "before_coverage": None if readings_unavailable else 0.0,
        "after_coverage": None if readings_unavailable else 0.0,
        "sufficient_data": False,
        "exclusion_reasons": reasons,
        "waiting_post_moisture": False,
        "inspection": None,
        "before_window": None,
        "after_window": None,
        "moisture_points": [],
        "flow_points": [],
    }
    if not confirmed or start is None or stop is None:
        return result

    before_start = start - timedelta(seconds=PRE_WINDOW_S)
    after_start = stop + timedelta(seconds=POST_DELAY_S)
    after_end = after_start + timedelta(seconds=POST_WINDOW_S)
    result["before_window"] = {"start": iso(before_start), "end": iso(start)}
    result["after_window"] = {"start": iso(after_start), "end": iso(after_end)}

    if now < after_end:
        reasons.append("pending_post_moisture")
        result["waiting_post_moisture"] = True
    if raw_cutoff is not None and min(before_start, start, after_start) < raw_cutoff:
        reasons.append("raw_history_expired")

    interfering = []
    for other in all_runs:
        if other is run or str(other.get("run_id") or "") == result["run_id"]:
            continue
        if str(other.get("greenhouse_id") or "") != gh or str(other.get("zone_id") or "") != zone:
            continue
        other_start = parse_moment(other.get("started_at"))
        other_stop = parse_moment(other.get("stopped_at"))
        if other_start is None:
            continue
        if other_stop is None:
            if other.get("status") == "running":
                other_stop = now
            else:
                continue
        if other_stop <= other_start:
            continue
        if overlaps(other_start, other_stop, before_start, start) or overlaps(other_start, other_stop, stop, after_end):
            interfering.append(str(other.get("run_id") or ""))
    if interfering:
        reasons.append("overlapping_irrigation")
        result["interfering_run_ids"] = sorted(set(interfering))

    if readings_unavailable:
        reasons.append("readings_unavailable")
        result["exclusion_reasons"] = list(dict.fromkeys(reasons))
        return result

    flow_points = valid_readings(_point_map(readings, gh, zone, "water_flow"), "water_flow")
    moisture_points = valid_readings(_point_map(readings, gh, zone, "soil_moisture"), "soil_moisture")
    flow = integrate_flow(flow_points, start, stop)
    before = _window(moisture_points, before_start, start, SENSOR_DEFINITIONS["soil_moisture"]["period_s"])
    after = _window(moisture_points, after_start, after_end, SENSOR_DEFINITIONS["soil_moisture"]["period_s"])
    result.update({
        "water_litres": flow["litres"],
        "flow_coverage": flow["coverage"],
        "before_moisture_pct": before["average"],
        "after_moisture_pct": after["average"],
        "before_coverage": before["coverage"],
        "after_coverage": after["coverage"],
        "moisture_points": [
            {"event_time": iso(point["event_time"]), "value": point["value"], "unit": point["unit"]}
            for point in moisture_points if before_start <= point["event_time"] < after_end
        ],
        "flow_points": [
            {"event_time": iso(point["event_time"]), "value": point["value"], "unit": point["unit"]}
            for point in flow_points if start - timedelta(seconds=SENSOR_DEFINITIONS["water_flow"]["period_s"]) < point["event_time"] < stop
        ],
    })
    if before["average"] is not None and after["average"] is not None:
        result["moisture_delta_pp"] = after["average"] - before["average"]

    for value, reason in (
        (flow["coverage"], "flow_coverage"),
        (before["coverage"], "before_moisture_coverage"),
        (after["coverage"], "after_moisture_coverage"),
    ):
        if value < MIN_COVERAGE:
            reasons.append(reason)
    result["exclusion_reasons"] = list(dict.fromkeys(reasons))
    result["sufficient_data"] = not result["exclusion_reasons"] and flow["litres"] is not None and result["moisture_delta_pp"] is not None

    if flow["litres"] == 0 and flow["coverage"] >= MIN_COVERAGE and "raw_history_expired" not in reasons:
        result["inspection"] = "pump_no_recorded_water"
    elif result["sufficient_data"] and flow["litres"] >= INEFFECTIVE_MIN_LITRES and result["moisture_delta_pp"] <= 0:
        result["inspection"] = "ineffective_watering"
    return result


def public_run(run: Mapping[str, Any], include_points: bool = False) -> Dict[str, Any]:
    fields = (
        "run_id", "greenhouse_id", "zone_id", "status", "start_source", "stop_reason", "started_at", "first_seen_at", "stopped_at",
        "actual_duration_s", "confirmed", "water_litres", "flow_coverage", "before_moisture_pct", "after_moisture_pct",
        "moisture_delta_pp", "before_coverage", "after_coverage", "sufficient_data", "exclusion_reasons",
        "waiting_post_moisture", "inspection", "before_window", "after_window", "interfering_run_ids",
    )
    result = {key: run.get(key) for key in fields if key in run}
    if include_points:
        result["moisture_points"] = run.get("moisture_points", [])
        result["flow_points"] = run.get("flow_points", [])
    return result


def _percent_change(current: Optional[float], previous: Optional[float]) -> Optional[float]:
    if current is None or previous is None or previous == 0:
        return None
    return (current - previous) / previous * 100.0


def _stats_days(stats: Sequence[Mapping[str, Any]]) -> Dict[str, List[Mapping[str, Any]]]:
    grouped: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for row in stats:
        if row.get("day"):
            grouped[str(row["day"])].append(row)
    return grouped


def _daily_water(rows: Sequence[Mapping[str, Any]], period_s: int) -> Tuple[Optional[float], int, Optional[float]]:
    values = [observed_litres(row, period_s) for row in rows]
    measured_pairs = [(row, value) for row, value in zip(rows, values) if value is not None]
    litres = sum(value for _row, value in measured_pairs) if measured_pairs else None
    measured_days = len({str(row["day"]) for row, _value in measured_pairs if row.get("day")})
    count = sum(int(row.get("count") or 0) for row, _value in measured_pairs)
    expected_rows = [row for row, value in zip(rows, values) if value is not None or int(row.get("expected_count") or 0) > 0]
    expected = sum(int(row.get("expected_count") or 0) for row in expected_rows)
    completeness = min(1.0, count / expected) if expected > 0 else None
    return litres, measured_days, completeness


def _period_metrics(
    analyses: Sequence[Mapping[str, Any]],
    start: datetime,
    end: datetime,
    stats: Sequence[Mapping[str, Any]],
    tz_name: str,
    include_sensor: bool = True,
    audit_unavailable: bool = False,
    daily_stats_unavailable: bool = False,
) -> Dict[str, Any]:
    local_start = start.astimezone(ZoneInfo(tz_name)).date()
    local_end = (end - timedelta(microseconds=1)).astimezone(ZoneInfo(tz_name)).date()
    selected_stats = [row for row in stats if local_start.isoformat() <= str(row.get("day")) <= local_end.isoformat()]
    if include_sensor and not daily_stats_unavailable:
        sensor_water, measured_days, completeness = _daily_water(selected_stats, SENSOR_DEFINITIONS["water_flow"]["period_s"])
    else:
        sensor_water = None
        measured_days = None if daily_stats_unavailable else 0
        completeness = None

    if audit_unavailable:
        return {
            "run_count": None,
            "confirmed_run_count": None,
            "total_duration_s": None,
            "pump_water_litres": None,
            "sensor_water_litres": sensor_water,
            "sufficient_runs": None,
            "ranking_eligible_runs": None,
            "inspection_count": None,
            "measured_days": measured_days,
            "data_completeness": completeness,
            "efficiency_pp_per_litre": None,
        }

    started = [run for run in analyses if (anchor := _run_anchor(run)) is not None and start <= anchor < end]
    active = [run for run in analyses if run["confirmed"] and overlaps(parse_moment(run["started_at"]), parse_moment(run["stopped_at"]), start, end)]
    duration = 0
    pump_water = 0.0
    water_missing = False
    for run in active:
        run_start = parse_moment(run["started_at"])
        run_stop = parse_moment(run["stopped_at"])
        duration += max(0, int((min(end, run_stop) - max(start, run_start)).total_seconds()))
        readings = run.get("_readings", [])
        clipped = integrate_flow(readings, max(start, run_start), min(end, run_stop))
        if clipped["litres"] is None:
            water_missing = True
        else:
            pump_water += clipped["litres"]
    eligible = [run for run in started if run["sufficient_data"] and (run["water_litres"] or 0) > 0]
    delta = sum(run["moisture_delta_pp"] for run in eligible)
    litres = sum(run["water_litres"] for run in eligible)
    return {
        "run_count": len(started),
        "confirmed_run_count": sum(1 for run in started if run["confirmed"]),
        "total_duration_s": duration,
        "pump_water_litres": None if water_missing and active else pump_water,
        "sensor_water_litres": sensor_water,
        "sufficient_runs": sum(1 for run in started if run["sufficient_data"]),
        "ranking_eligible_runs": len(eligible),
        "inspection_count": sum(1 for run in started if run.get("inspection")),
        "measured_days": measured_days,
        "data_completeness": completeness,
        "efficiency_pp_per_litre": delta / litres if litres > 0 else None,
    }


def _run_preference(item: Mapping[str, Any]) -> Tuple[bool, bool, bool, bool]:
    return (
        item.get("status") == "completed",
        bool(item.get("stopped_at")),
        not bool(item.get("start_uncertain")),
        item.get("actual_duration_s") is not None,
    )


def build_weekly_report(
    runs: Sequence[Mapping[str, Any]],
    readings: Mapping[Any, Iterable[Any]],
    daily_stats: Sequence[Mapping[str, Any]],
    week_start: date,
    now: datetime,
    tz_name: str = TIMEZONE,
    gh: Optional[str] = None,
    zone: Optional[str] = None,
    source_errors: Optional[Mapping[str, str]] = None,
    audit_truncated: bool = False,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    now = parse_moment(now)
    if now is None:
        raise ValueError("now phải có timezone")
    start, end = week_bounds(week_start, tz_name)
    previous_start = start - timedelta(days=7)
    current_end = min(now, end)
    provisional = now < end
    comparison_end = previous_start + max(timedelta(0), current_end - start) if provisional else end - timedelta(days=7)
    errors = dict(source_errors or {})
    audit_unavailable = "audit" in errors
    daily_stats_unavailable = "daily_stats" in errors
    readings_unavailable = "readings" in errors
    raw_cutoff = now - timedelta(days=RAW_RETENTION_DAYS)

    selected_runs = [run for run in runs if (not gh or run.get("greenhouse_id") == gh) and (not zone or run.get("zone_id") == zone)]
    unique_runs: Dict[str, Mapping[str, Any]] = {}
    for run in selected_runs:
        run_id = str(run.get("run_id") or "")
        if not run_id:
            continue
        incumbent = unique_runs.get(run_id)
        if incumbent is None or _run_preference(run) > _run_preference(incumbent):
            unique_runs[run_id] = run
    selected_runs = list(unique_runs.values())
    selected_stats = [row for row in daily_stats if (not gh or row.get("greenhouse_id") in (None, gh)) and (not zone or row.get("zone_id") == zone)]
    analyses: List[Dict[str, Any]] = []
    for run in selected_runs:
        analysis = analyse_run(run, selected_runs, readings, now, raw_cutoff, readings_unavailable=readings_unavailable)
        analysis["_readings"] = _point_map(readings, analysis["greenhouse_id"], analysis["zone_id"], "water_flow")
        analyses.append(analysis)

    summary = _period_metrics(
        analyses, start, end, selected_stats, tz_name,
        audit_unavailable=audit_unavailable, daily_stats_unavailable=daily_stats_unavailable,
    )
    previous = _period_metrics(
        analyses, previous_start, comparison_end, selected_stats, tz_name,
        include_sensor=not provisional or comparison_end.astimezone(ZoneInfo(tz_name)).time() == time.min,
        audit_unavailable=audit_unavailable, daily_stats_unavailable=daily_stats_unavailable,
    )

    days = []
    stats_by_day = _stats_days(selected_stats)
    for index in range(7):
        local_day = week_start + timedelta(days=index)
        day_start = datetime.combine(local_day, time.min, tzinfo=ZoneInfo(tz_name)).astimezone(timezone.utc)
        day_end = day_start + timedelta(days=1)
        metrics = _period_metrics(
            analyses, day_start, day_end, stats_by_day.get(local_day.isoformat(), []), tz_name,
            audit_unavailable=audit_unavailable, daily_stats_unavailable=daily_stats_unavailable,
        )
        metrics["day"] = local_day.isoformat()
        metrics["partial"] = now < day_end
        days.append(metrics)

    topology = SENSOR_CATALOG["topology"]
    targets = []
    greenhouse_ids = [gh] if gh else [f"gh{number:02d}" for number in range(1, int(topology["greenhouses"]) + 1)]
    for greenhouse_id in greenhouse_ids:
        zone_ids = [zone] if zone else [f"z{number}" for number in range(1, int(topology["zones_per_greenhouse"]) + 1)]
        targets.extend((greenhouse_id, zone_id) for zone_id in zone_ids)
    zones = []
    for greenhouse_id, zone_id in targets:
        scope_runs = [run for run in analyses if run["greenhouse_id"] == greenhouse_id and run["zone_id"] == zone_id]
        scope_stats = [row for row in selected_stats if row.get("zone_id") == zone_id and row.get("greenhouse_id") in (None, greenhouse_id)]
        metrics = _period_metrics(
            scope_runs, start, end, scope_stats, tz_name,
            audit_unavailable=audit_unavailable, daily_stats_unavailable=daily_stats_unavailable,
        )
        metrics.update({"greenhouse_id": greenhouse_id, "zone_id": zone_id})
        zones.append(metrics)

    ranking = []
    for greenhouse_id in greenhouse_ids:
        scope_runs = [run for run in analyses if run["greenhouse_id"] == greenhouse_id]
        scope_stats = [row for row in selected_stats if row.get("greenhouse_id") in (None, greenhouse_id)]
        metrics = _period_metrics(
            scope_runs, start, end, scope_stats, tz_name,
            audit_unavailable=audit_unavailable, daily_stats_unavailable=daily_stats_unavailable,
        )
        if audit_unavailable:
            ranking.append({
                "greenhouse_id": greenhouse_id,
                "run_count": None,
                "eligible_runs": None,
                "sufficient_runs": None,
                "efficiency_pp_per_litre": None,
                "rank": None,
                "status": "source_unavailable",
            })
            continue
        eligible = metrics["ranking_eligible_runs"]
        ranking.append({
            "greenhouse_id": greenhouse_id,
            "run_count": metrics["run_count"],
            "eligible_runs": eligible,
            "sufficient_runs": metrics["sufficient_runs"],
            "efficiency_pp_per_litre": metrics["efficiency_pp_per_litre"] if eligible >= MIN_RANKING_RUNS else None,
            "rank": None,
            "status": "ranked" if eligible >= MIN_RANKING_RUNS else "insufficient_data",
        })
    ranked = sorted((row for row in ranking if row["status"] == "ranked"), key=lambda row: (-row["efficiency_pp_per_litre"], row["greenhouse_id"]))
    for index, row in enumerate(ranked, 1):
        row["rank"] = index
    ranking.sort(key=lambda row: (row["rank"] is None, row["rank"] or 0, row["greenhouse_id"]))

    current_runs = []
    for run in analyses:
        anchor = _run_anchor(run)
        started_at = parse_moment(run.get("started_at"))
        stopped_at = parse_moment(run.get("stopped_at"))
        if anchor and start <= anchor < end:
            current_runs.append(run)
        elif started_at and stopped_at and overlaps(started_at, stopped_at, start, end):
            current_runs.append(run)
        elif anchor and stopped_at and overlaps(anchor, stopped_at, start, end):
            current_runs.append(run)
    current_runs.sort(key=lambda run: run.get("started_at") or run.get("first_seen_at") or "", reverse=True)
    comparison = {}
    for key in ("run_count", "total_duration_s", "pump_water_litres", "sensor_water_litres"):
        comparison[key] = {"current": summary[key], "previous": previous[key], "change_pct": _percent_change(summary[key], previous[key])}

    report = {
        "week_start": week_start.isoformat(),
        "week_end": (week_start + timedelta(days=7)).isoformat(),
        "timezone": tz_name,
        "filters": {"gh": gh, "zone": zone},
        "generated_at": iso(now),
        "provisional": provisional,
        "criteria": {
            "pre_window_s": PRE_WINDOW_S,
            "post_delay_s": POST_DELAY_S,
            "post_window_s": POST_WINDOW_S,
            "min_coverage": MIN_COVERAGE,
            "ineffective_min_litres": INEFFECTIVE_MIN_LITRES,
            "min_ranking_runs": MIN_RANKING_RUNS,
            "demo_thresholds": True,
        },
        "summary": summary,
        "comparison": {"previous_week_start": previous_start.astimezone(ZoneInfo(tz_name)).date().isoformat(), "comparison_end": iso(comparison_end), "metrics": comparison},
        "days": days,
        "zones": zones,
        "ranking": ranking,
        "runs": [public_run(run) for run in current_runs],
        "data_quality": {
            "source_errors": errors,
            "audit_truncated": audit_truncated,
            "raw_retention_days": RAW_RETENTION_DAYS,
            "raw_detail_limited": start < raw_cutoff or any("raw_history_expired" in run["exclusion_reasons"] for run in current_runs),
            "notes": [
                "sensor_water_includes_pump_off",
                "run_water_and_duration_split_by_day",
                "run_count_and_moisture_assigned_to_start_day",
                "full_run_used_for_moisture_efficiency",
                "ranking_uses_full_period_not_run_pages",
                "efficiency_is_observed_sensor_response",
            ],
        },
    }
    return report, [public_run(run, include_points=True) for run in current_runs]
