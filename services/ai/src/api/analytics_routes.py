from datetime import date, datetime, timedelta, timezone
import math
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request
import numpy as np

from src.api.dependencies import get_service
from src.core.catalog import (
    get_all_sensor_types,
    get_catalog_version,
    get_sensors_by_type,
    get_timezone,
    is_valid_sensor_type,
    normalize_sensor_type,
)
from src.core.greenhouse_ai_service import GreenhouseAIService
from src.database import get_db_session
from src.database.irrigation_events import IrrigationEvent
from src.database.sensor_data import SensorData

router = APIRouter()


def _resolve_date_range(days: int, start_date: Optional[date], end_date: Optional[date], max_days: int = 90):
    tz = get_timezone()
    if start_date is not None and end_date is not None:
        if end_date < start_date:
            raise HTTPException(status_code=400, detail="end_date must be >= start_date")
        if (end_date - start_date).days >= max_days:
            raise HTTPException(status_code=400, detail=f"Date range cannot exceed {max_days} days")
        from_day, to_day = start_date, end_date
    else:
        to_day = datetime.now(tz).date()
        from_day = to_day - timedelta(days=days - 1)
    start_dt = datetime(from_day.year, from_day.month, from_day.day, tzinfo=tz).astimezone(timezone.utc)
    end_dt = (
        datetime(to_day.year, to_day.month, to_day.day, tzinfo=tz) + timedelta(days=1)
    ).astimezone(timezone.utc)
    return from_day, to_day, start_dt, end_dt


def _pearson(xs: List[float], ys: List[float]) -> Optional[float]:
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    arr_x = np.array(xs, dtype=float)
    arr_y = np.array(ys, dtype=float)
    std_x = float(np.std(arr_x))
    std_y = float(np.std(arr_y))
    if std_x < 1e-12 or std_y < 1e-12:
        return None
    corr = float(np.corrcoef(arr_x, arr_y)[0, 1])
    if math.isnan(corr) or math.isinf(corr):
        return None
    return round(corr, 4)


def _load_local_sensor_rows(gh: str, zone: Optional[str], start_dt: datetime, end_dt: datetime) -> List[Dict[str, Any]]:
    try:
        with get_db_session() as session:
            query = session.query(SensorData).filter(
                SensorData.greenhouse_id == gh,
                SensorData.timestamp >= start_dt,
                SensorData.timestamp <= end_dt,
            )
            if zone:
                query = query.filter(SensorData.zone_id == zone)
            rows = query.order_by(SensorData.timestamp.asc()).all()
            return [r.to_sensor_dict() for r in rows]
    except Exception:
        return []


@router.get("/history")
async def get_historical_analysis(
    request: Request,
    gh: str = Query("gh01"),
    zone: Optional[str] = Query("z1"),
    days: int = Query(7, ge=1, le=90),
    start_date: Optional[date] = Query(None),
    end_date: Optional[date] = Query(None),
    service: GreenhouseAIService = Depends(get_service),
):
    auth_header = request.headers.get("Authorization")
    from_day, to_day, start_dt, end_dt = _resolve_date_range(days, start_date, end_date)
    sensors_meta = get_sensors_by_type()
    eff_zone = None if zone == "all" else zone

    sensor_stats: Dict[str, Dict[str, Any]] = {}
    daily_map: Dict[str, Dict[str, Any]] = {}

    for stype, meta in sensors_meta.items():
        stats = await service.core_ops_integration.get_daily_stats(
            gh,
            stype,
            zone=eff_zone,
            from_day=from_day,
            to_day=to_day,
            auth_header=auth_header,
        )
        if not stats:
            # Fallback to aggregates for shorter ranges
            if (to_day - from_day).days <= 14:
                aggs = await service.core_ops_integration.get_aggregates(
                    gh, stype, start_dt, end_dt, zone=eff_zone, max_items=1500, auth_header=auth_header
                )
                if aggs:
                    vals = [a["avg"] for a in aggs if a.get("avg") is not None]
                    mins = [a["min"] for a in aggs if a.get("min") is not None]
                    maxs = [a["max"] for a in aggs if a.get("max") is not None]
                    counts = sum(int(a.get("count") or 1) for a in aggs)
                    if vals:
                        sensor_stats[stype] = {
                            "label": meta["label"],
                            "unit": meta["unit"],
                            "scope": meta["scope"],
                            "min": round(float(min(mins or vals)), 3),
                            "max": round(float(max(maxs or vals)), 3),
                            "avg": round(float(sum(vals) / len(vals)), 3),
                            "p95": round(float(np.percentile(vals, 95)), 3),
                            "completeness": None,
                            "pct_in_range": None,
                            "count": counts,
                        }
            continue

        mins = [r["min"] for r in stats if r.get("min") is not None]
        maxs = [r["max"] for r in stats if r.get("max") is not None]
        avgs = [r["avg"] for r in stats if r.get("avg") is not None]
        p95s = [r["p95"] for r in stats if r.get("p95") is not None]
        comps = [r["completeness"] for r in stats if r.get("completeness") is not None]
        pcts = [r["pct_in_range"] for r in stats if r.get("pct_in_range") is not None]
        total_cnt = sum(int(r.get("count") or 0) for r in stats)

        if avgs or mins or maxs:
            sensor_stats[stype] = {
                "label": meta["label"],
                "unit": meta["unit"],
                "scope": meta["scope"],
                "min": round(float(min(mins)), 3) if mins else None,
                "max": round(float(max(maxs)), 3) if maxs else None,
                "avg": round(float(sum(avgs) / len(avgs)), 3) if avgs else None,
                "p95": round(float(max(p95s)), 3) if p95s else None,
                "completeness": round(float(sum(comps) / len(comps)), 3) if comps else None,
                "pct_in_range": round(float(sum(pcts) / len(pcts)), 3) if pcts else None,
                "count": total_cnt,
            }

        for r in stats:
            day_str = r.get("day")
            if not day_str:
                continue
            d_entry = daily_map.setdefault(day_str, {"day": day_str})
            if r.get("avg") is not None:
                d_entry[stype] = round(float(r["avg"]), 3)

    # Fallback to local SQLite/Postgres SensorData if Big Data yielded nothing
    if not sensor_stats:
        local_rows = _load_local_sensor_rows(gh, eff_zone, start_dt, end_dt)
        if local_rows:
            for stype, meta in sensors_meta.items():
                vals = [float(r[stype]) for r in local_rows if r.get(stype) is not None]
                if vals:
                    sensor_stats[stype] = {
                        "label": meta["label"],
                        "unit": meta["unit"],
                        "scope": meta["scope"],
                        "min": round(float(min(vals)), 3),
                        "max": round(float(max(vals)), 3),
                        "avg": round(float(sum(vals) / len(vals)), 3),
                        "p95": round(float(np.percentile(vals, 95)), 3),
                        "completeness": None,
                        "pct_in_range": None,
                        "count": len(vals),
                    }
            for r in local_rows:
                day_str = str(r.get("timestamp", ""))[:10]
                if day_str:
                    d_entry = daily_map.setdefault(day_str, {"day": day_str})
                    for stype in sensors_meta:
                        if r.get(stype) is not None and stype not in d_entry:
                            d_entry[stype] = round(float(r[stype]), 3)

    alerts = await service.core_ops_integration.get_alerts(
        gh, status="all", start_dt=start_dt, end_dt=end_dt, limit=200, auth_header=auth_header
    )
    if eff_zone:
        alerts = [a for a in alerts if a.get("zone_id") in (eff_zone, None)]

    by_rule: Dict[str, int] = {}
    active_cnt = 0
    crit_cnt = 0
    warn_cnt = 0
    for a in alerts:
        if not a.get("resolved"):
            active_cnt += 1
        if a.get("severity") == "critical":
            crit_cnt += 1
        elif a.get("severity") == "warning":
            warn_cnt += 1
        rule = a.get("rule") or "unknown"
        by_rule[rule] = by_rule.get(rule, 0) + 1

    alerts_summary = {
        "total": len(alerts),
        "active": active_cnt,
        "critical": crit_cnt,
        "warning": warn_cnt,
        "by_rule": by_rule,
    }

    # Irrigation events from core or local DB
    irr_events = await service.core_ops_integration.get_irrigation_history(
        gh=gh, zone=eff_zone, days_back=(to_day - from_day).days + 1, auth_header=auth_header
    )
    local_irr: List[IrrigationEvent] = []
    if not irr_events:
        try:
            with get_db_session() as session:
                q = session.query(IrrigationEvent).filter(
                    IrrigationEvent.greenhouse_id == gh,
                    IrrigationEvent.start_time >= start_dt,
                    IrrigationEvent.start_time <= end_dt,
                )
                if eff_zone:
                    q = q.filter(IrrigationEvent.zone_id == eff_zone)
                local_irr = q.all()
        except Exception:
            local_irr = []

    if irr_events:
        total_events = len(irr_events)
        durations = [float(e.get("duration_minutes") or (e.get("duration_s", 0) / 60.0)) for e in irr_events]
        total_minutes = round(sum(durations), 2)
        liters_list = [float(e["water_liters"]) for e in irr_events if e.get("water_liters") is not None]
        est_liters = round(sum(liters_list), 2) if liters_list else round(total_minutes * 8.0, 2)
        improvements = [
            float(e["soil_moisture_after"]) - float(e["soil_moisture_before"])
            for e in irr_events
            if e.get("soil_moisture_before") is not None and e.get("soil_moisture_after") is not None
        ]
        sm_improvement = round(sum(improvements) / len(improvements), 2) if improvements else None
    elif local_irr:
        total_events = len(local_irr)
        total_minutes = round(sum(float(e.duration_minutes or 0.0) for e in local_irr), 2)
        liters_vals = [float(e.water_liters) for e in local_irr if e.water_liters is not None]
        est_liters = round(sum(liters_vals), 2) if liters_vals else round(total_minutes * 8.0, 2)
        improvements = [
            float(e.soil_moisture_after - e.soil_moisture_before)
            for e in local_irr
            if e.soil_moisture_before is not None and e.soil_moisture_after is not None
        ]
        sm_improvement = round(sum(improvements) / len(improvements), 2) if improvements else None
    else:
        total_events = 0
        total_minutes = 0.0
        est_liters = None
        sm_improvement = None

    avg_duration = round(total_minutes / total_events, 2) if total_events > 0 else 0.0
    has_data = bool(sensor_stats)
    daily_series = sorted(daily_map.values(), key=lambda x: x["day"])

    return {
        "greenhouse_id": gh,
        "zone_id": eff_zone,
        "period": f"{from_day.isoformat()} to {to_day.isoformat()}",
        "from_day": from_day.isoformat(),
        "to_day": to_day.isoformat(),
        "has_data": has_data,
        "message": None if has_data else "Chưa có dữ liệu cảm biến trong khoảng thời gian đã chọn.",
        "sensor_stats": sensor_stats,
        "daily_series": daily_series,
        "alerts_summary": alerts_summary,
        "irrigation_events": total_events,
        "total_irrigation_minutes": total_minutes,
        "estimated_water_liters": est_liters,
        "average_irrigation_duration": avg_duration,
        "soil_moisture_improvement": sm_improvement,
    }


@router.get("/correlation")
async def get_sensor_correlation(
    request: Request,
    gh: str = Query("gh01"),
    zone: str = Query("z1"),
    days: int = Query(7, ge=1, le=31),
    start_date: Optional[date] = Query(None),
    end_date: Optional[date] = Query(None),
    target_sensor: str = Query("soil_moisture"),
    service: GreenhouseAIService = Depends(get_service),
):
    norm_target = normalize_sensor_type(target_sensor)
    if not is_valid_sensor_type(norm_target):
        raise HTTPException(status_code=400, detail=f"Invalid target_sensor: {target_sensor}")

    auth_header = request.headers.get("Authorization")
    from_day, to_day, start_dt, end_dt = _resolve_date_range(days, start_date, end_date)
    sensors_meta = get_sensors_by_type()
    all_sensors = get_all_sensor_types()

    # Align buckets by window_start (or day when range > 7 days / aggregates empty)
    buckets: Dict[str, Dict[str, float]] = {}
    if (to_day - from_day).days <= 7:
        for stype in all_sensors:
            items = await service.core_ops_integration.get_aggregates(
                gh, stype, start_dt, end_dt, zone=zone, max_items=2000, auth_header=auth_header
            )
            for item in items:
                ts = item.get("window_start")
                val = item.get("avg")
                if ts and val is not None:
                    buckets.setdefault(ts, {})[stype] = float(val)

    if not buckets:
        for stype in all_sensors:
            stats = await service.core_ops_integration.get_daily_stats(
                gh, stype, zone=zone, from_day=from_day, to_day=to_day, auth_header=auth_header
            )
            for row in stats:
                day_str = row.get("day")
                val = row.get("avg")
                if day_str and val is not None:
                    buckets.setdefault(day_str, {})[stype] = float(val)

    if not buckets:
        for row in _load_local_sensor_rows(gh, zone, start_dt, end_dt):
            ts = row.get("timestamp")
            if not ts:
                continue
            b = buckets.setdefault(ts, {})
            for stype in all_sensors:
                if row.get(stype) is not None:
                    b[stype] = float(row[stype])

    sample_buckets = len(buckets)
    has_data = sample_buckets >= 3

    correlations: List[Dict[str, Any]] = []
    for stype in all_sensors:
        if stype == norm_target:
            continue
        pairs = [
            (b[norm_target], b[stype])
            for b in buckets.values()
            if norm_target in b and stype in b
        ]
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        r_val = _pearson(xs, ys)
        meta = sensors_meta[stype]
        correlations.append({
            "sensor_type": stype,
            "label": meta["label"],
            "unit": meta["unit"],
            "scope": meta["scope"],
            "r": r_val,
            "n_pairs": len(pairs),
        })

    # Pairwise matrix across all 10 sensors
    matrix: Dict[str, Dict[str, Optional[float]]] = {}
    for sa in all_sensors:
        matrix[sa] = {}
        for sb in all_sensors:
            if sa == sb:
                has_sa = sum(1 for b in buckets.values() if sa in b) >= 3
                matrix[sa][sb] = 1.0 if has_sa else None
                continue
            pairs = [(b[sa], b[sb]) for b in buckets.values() if sa in b and sb in b]
            matrix[sa][sb] = _pearson([p[0] for p in pairs], [p[1] for p in pairs])

    target_label = sensors_meta[norm_target]["label"]
    valid_corrs = [c for c in correlations if c["r"] is not None]
    if valid_corrs:
        strongest = max(valid_corrs, key=lambda c: abs(c["r"]))
        direction = "thuận" if strongest["r"] > 0 else "nghịch"
        explanation = (
            f"Tính trên {sample_buckets} mẫu đồng bộ tại {gh}/{zone}: tương quan mạnh nhất với "
            f"{target_label} là {strongest['label']} (r = {strongest['r']}, tương quan {direction}, n = {strongest['n_pairs']})."
        )
    else:
        explanation = (
            f"Chưa đủ cặp dữ liệu đồng bộ (>= 3 mẫu có biến thiên) để tính tương quan Pearson cho {target_label} tại {gh}/{zone}."
        )

    return {
        "greenhouse_id": gh,
        "zone_id": zone,
        "target_sensor": norm_target,
        "target_label": target_label,
        "period": f"{from_day.isoformat()} to {to_day.isoformat()}",
        "has_data": has_data and bool(valid_corrs),
        "sample_buckets": sample_buckets,
        "correlations": correlations,
        "matrix": matrix,
        "explanation": explanation,
    }


@router.get("/forecast")
async def get_sensor_forecast(
    request: Request,
    gh: str = Query("gh01"),
    zone: str = Query("z1"),
    sensor_type: str = Query("soil_moisture"),
    horizon_minutes: int = Query(180, ge=30, le=360),
    lookback_hours: int = Query(6, ge=1, le=48),
    service: GreenhouseAIService = Depends(get_service),
):
    norm_sensor = normalize_sensor_type(sensor_type)
    if not is_valid_sensor_type(norm_sensor):
        raise HTTPException(status_code=400, detail=f"Invalid sensor_type: {sensor_type}")

    auth_header = request.headers.get("Authorization")
    meta = get_sensors_by_type()[norm_sensor]
    rule = meta.get("status_rule") or {}
    thresholds = {
        "normal_min": rule.get("normal_min"),
        "normal_max": rule.get("normal_max"),
        "critical_below": rule.get("critical_below"),
        "critical_above": rule.get("critical_above"),
    }
    valid_min = float((meta.get("valid_range") or {}).get("min", -1e9))
    valid_max = float((meta.get("valid_range") or {}).get("max", 1e9))

    end_dt = datetime.now(timezone.utc)
    start_dt = end_dt - timedelta(hours=lookback_hours)

    observed_points: List[Dict[str, Any]] = []
    aggs = await service.core_ops_integration.get_aggregates(
        gh, norm_sensor, start_dt, end_dt, zone=zone, max_items=1000, auth_header=auth_header
    )
    for a in aggs:
        if a.get("window_start") and a.get("avg") is not None:
            observed_points.append({"timestamp": a["window_start"], "value": float(a["avg"])})

    if not observed_points:
        readings = await service.core_ops_integration.get_readings(
            gh, norm_sensor, start_dt, end_dt, zone=zone, limit=500, auth_header=auth_header
        )
        for r in readings:
            if r.get("event_time") and r.get("value") is not None:
                observed_points.append({"timestamp": r["event_time"], "value": float(r["value"])})

    if not observed_points:
        for row in _load_local_sensor_rows(gh, zone, start_dt, end_dt):
            if row.get("timestamp") and row.get(norm_sensor) is not None:
                observed_points.append({"timestamp": row["timestamp"], "value": float(row[norm_sensor])})

    observed_points.sort(key=lambda p: p["timestamp"])
    # Keep at most last 120 points for clean UI payload
    observed_points = observed_points[-120:]

    if len(observed_points) < 3:
        current_val = observed_points[-1]["value"] if observed_points else None
        return {
            "greenhouse_id": gh,
            "zone_id": zone,
            "sensor_type": norm_sensor,
            "label": meta["label"],
            "unit": meta["unit"],
            "scope": meta["scope"],
            "has_data": False,
            "current_value": current_val,
            "thresholds": thresholds,
            "trend_per_hour": None,
            "hours_until_warning": None,
            "hours_until_critical": None,
            "observed_points": observed_points,
            "forecast_points": [],
            "explanation": f"Chưa đủ chuỗi dữ liệu thực (>= 3 điểm) trong {lookback_hours} giờ qua để dự báo {meta['label']}.",
        }

    # Parse timestamps in hours relative to first point
    parsed_pts = []
    for p in observed_points:
        try:
            dt = datetime.fromisoformat(str(p["timestamp"]).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            parsed_pts.append((dt, p["value"]))
        except ValueError:
            continue

    if len(parsed_pts) < 3:
        return {
            "greenhouse_id": gh,
            "zone_id": zone,
            "sensor_type": norm_sensor,
            "label": meta["label"],
            "unit": meta["unit"],
            "scope": meta["scope"],
            "has_data": False,
            "current_value": parsed_pts[-1][1] if parsed_pts else None,
            "thresholds": thresholds,
            "trend_per_hour": None,
            "hours_until_warning": None,
            "hours_until_critical": None,
            "observed_points": observed_points,
            "forecast_points": [],
            "explanation": "Dữ liệu thời gian không hợp lệ để nội suy xu hướng.",
        }

    t0 = parsed_pts[0][0]
    xs_h = np.array([(dt - t0).total_seconds() / 3600.0 for dt, _ in parsed_pts], dtype=float)
    ys = np.array([val for _, val in parsed_pts], dtype=float)

    # Linear slope (per hour)
    if float(np.ptp(xs_h)) > 1e-6:
        slope, intercept = np.polyfit(xs_h, ys, 1)
        residuals = ys - (slope * xs_h + intercept)
        rmse = float(np.sqrt(np.mean(residuals ** 2)))
    else:
        slope = 0.0
        rmse = float(np.std(ys))

    # Microclimate adjustment using current zone conditions
    latest = await service.core_ops_integration.get_zone_latest(gh, zone, auth_header=auth_header)
    flat = latest.get("flat_values") or {}
    micro_note = ""
    if norm_sensor == "soil_moisture":
        temp = flat.get("temperature")
        hum = flat.get("humidity")
        flow = flat.get("water_flow")
        if flow is not None and flow > 0.5:
            slope = max(float(slope), 2.0)
            micro_note = " Bơm đang cấp nước nên độ ẩm đất có xu hướng tăng."
        else:
            evap_adj = 0.0
            if temp is not None and temp > 30:
                evap_adj -= 0.3 * ((temp - 30) / 10.0)
            if hum is not None and hum < 50:
                evap_adj -= 0.2 * ((50 - hum) / 30.0)
            slope = float(slope) + evap_adj

    trend_per_hour = round(float(slope), 4)
    last_dt, current_val = parsed_pts[-1]
    spread = max(rmse, abs(current_val) * 0.02, 0.5)

    forecast_points: List[Dict[str, Any]] = []
    steps = max(1, horizon_minutes // 15)
    for step_idx in range(1, steps + 1):
        h_ahead = (step_idx * 15) / 60.0
        f_dt = last_dt + timedelta(minutes=step_idx * 15)
        pred = float(np.clip(current_val + trend_per_hour * h_ahead, valid_min, valid_max))
        band = spread * math.sqrt(h_ahead + 0.25)
        forecast_points.append({
            "timestamp": f_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "value": round(pred, 3),
            "lower": round(float(np.clip(pred - band, valid_min, valid_max)), 3),
            "upper": round(float(np.clip(pred + band, valid_min, valid_max)), 3),
        })

    def _hours_to_threshold(low_t: Optional[float], high_t: Optional[float]) -> Optional[float]:
        if (low_t is not None and current_val < low_t) or (high_t is not None and current_val > high_t):
            return 0.0
        candidates = []
        if low_t is not None and trend_per_hour < -1e-6:
            candidates.append((low_t - current_val) / trend_per_hour)
        if high_t is not None and trend_per_hour > 1e-6:
            candidates.append((high_t - current_val) / trend_per_hour)
        pos = [round(c, 2) for c in candidates if c >= 0]
        return min(pos) if pos else None

    hours_until_warning = _hours_to_threshold(thresholds["normal_min"], thresholds["normal_max"])
    hours_until_critical = _hours_to_threshold(thresholds["critical_below"], thresholds["critical_above"])

    direction_txt = "tăng" if trend_per_hour > 0.05 else ("giảm" if trend_per_hour < -0.05 else "ổn định")
    explanation = (
        f"{meta['label']} tại {gh}/{zone} đang {direction_txt} với tốc độ {trend_per_hour:+.2f} {meta['unit']}/giờ "
        f"(hiện tại {current_val:.2f} {meta['unit']}, dựa trên {len(parsed_pts)} điểm thực tế).{micro_note}"
    ).strip()

    return {
        "greenhouse_id": gh,
        "zone_id": zone,
        "sensor_type": norm_sensor,
        "label": meta["label"],
        "unit": meta["unit"],
        "scope": meta["scope"],
        "has_data": True,
        "current_value": round(current_val, 3),
        "thresholds": thresholds,
        "trend_per_hour": trend_per_hour,
        "hours_until_warning": hours_until_warning,
        "hours_until_critical": hours_until_critical,
        "observed_points": observed_points,
        "forecast_points": forecast_points,
        "explanation": explanation,
    }


@router.get("/optimize")
async def get_optimization_recommendation(
    request: Request,
    gh: str = Query("gh01"),
    zone: Optional[str] = Query("z1"),
    days: int = Query(14, ge=1, le=90),
    start_date: Optional[date] = Query(None),
    end_date: Optional[date] = Query(None),
    service: GreenhouseAIService = Depends(get_service),
):
    auth_header = request.headers.get("Authorization")
    eff_days = (end_date - start_date).days + 1 if (start_date and end_date) else days
    eff_days = max(1, min(90, eff_days))
    sched = await service.get_optimized_irrigation_schedule(
        days=eff_days, gh=gh, zone=zone or "z1", auth_header=auth_header
    )
    flat_schedule = []
    if sched.get("schedule"):
        for slot in sched["schedule"][0].get("schedule", []):
            hour = int(slot["time"].split(":")[0])
            flat_schedule.append({
                "hour": hour,
                "duration_minutes": slot["duration_minutes"],
                "effectiveness_score": slot["effectiveness"],
                "frequency": "daily",
                "reason": slot.get("reason", ""),
            })
    return {
        "greenhouse_id": gh,
        "zone_id": zone,
        "schedule": flat_schedule,
        "explanation": sched.get("recommendation", ""),
    }


@router.get("/model-performance", response_model=Dict[str, Any])
async def get_model_performance(service: GreenhouseAIService = Depends(get_service)):
    models_info: Dict[str, Any] = {
        "catalog_version": get_catalog_version(),
        "llm_enabled": bool(service.openai_client and service.openai_client.enabled),
    }

    try:
        irrigation_model = service.model_registry.get_model("irrigation")
        feature_importance_data = None
        if hasattr(irrigation_model, "get_feature_importance"):
            imp_df = irrigation_model.get_feature_importance()
            if imp_df is not None and not imp_df.empty:
                feature_importance_data = imp_df.to_dict(orient="records")
        models_info["irrigation"] = {
            "version": irrigation_model.version,
            "sensors": get_all_sensor_types(),
            "metrics": getattr(irrigation_model, "metrics", {}),
            "feature_importance": feature_importance_data,
        }
    except Exception as exc:
        models_info["irrigation"] = {"error": str(exc)}

    try:
        chatbot_model = service.model_registry.get_model("chatbot")
        models_info["chatbot"] = {
            "version": chatbot_model.version,
            "intents": getattr(chatbot_model, "intents", []),
            "metrics": getattr(chatbot_model, "metrics", {}),
        }
    except Exception as exc:
        models_info["chatbot"] = {"error": str(exc)}

    models_info["available_models"] = service.model_registry.list_available_models()
    models_info["api_usage"] = {
        "total_calls": service.stats.get("api_calls", 0),
        "last_call": (
            service.stats["last_api_call"].isoformat() if service.stats.get("last_api_call") else None
        ),
    }
    return models_info
