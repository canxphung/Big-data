"""API báo cáo hiệu quả tưới, dùng cùng quyền đọc với Audit Log."""
from __future__ import annotations

import base64
import json
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request
from redis import RedisError

from config.sensor_catalog import SENSOR_CATALOG
from src.adapters.bigdata.irrigation_analytics import IrrigationAnalyticsAdapter
from src.adapters.bigdata.pump_commands import GREENHOUSE_ID_RE, ZONE_ID_RE
from src.api.audit_auth import allowed_audit_roles, extract_verified_identity
from src.core.ports import DependencyUnavailable
from src.infrastructure import get_service_factory

router = APIRouter()
MAX_RUN_PAGE_LIMIT = 50
DEPENDENCY_ERRORS = (DependencyUnavailable, RedisError)


def _require_analytics_reader(request: Request):
    identity = extract_verified_identity(request.headers)
    if identity is None:
        raise HTTPException(status_code=401, detail="Yêu cầu xác thực hợp lệ để xem phân tích hiệu quả tưới.")
    if identity.role not in allowed_audit_roles():
        raise HTTPException(status_code=403, detail="Chỉ quản trị viên hoặc quản lý mới được xem phân tích hiệu quả tưới.")
    return identity


def _adapter() -> IrrigationAnalyticsAdapter:
    factory = get_service_factory()
    return IrrigationAnalyticsAdapter(
        factory.create_redis_client().redis,
        factory.create_time_series_repository(),
        factory.create_daily_stats_repository(),
    )


def _filters(week_start: Optional[date], gh: Optional[str], zone: Optional[str]) -> tuple[date, Optional[str], Optional[str]]:
    tz_name = SENSOR_CATALOG["topology"]["timezone"]
    today = datetime.now(ZoneInfo(tz_name)).date()
    resolved = week_start or today - timedelta(days=today.weekday())
    if resolved.weekday() != 0:
        raise HTTPException(status_code=400, detail="week_start phải là thứ Hai theo múi giờ nhà kính")
    current_monday = today - timedelta(days=today.weekday())
    if resolved > current_monday:
        raise HTTPException(status_code=400, detail="week_start không được ở tuần tương lai")
    if gh and not GREENHOUSE_ID_RE.match(gh):
        raise HTTPException(status_code=400, detail="gh phải có dạng ghNN")
    if zone and not ZONE_ID_RE.match(zone):
        raise HTTPException(status_code=400, detail="zone phải có dạng zN")
    if zone and not gh:
        raise HTTPException(status_code=400, detail="Cần chọn gh khi lọc zone")
    return resolved, gh or None, zone or None


def _encode_cursor(offset: int, week_start: date, gh: Optional[str], zone: Optional[str]) -> str:
    raw = json.dumps({"offset": offset, "week": week_start.isoformat(), "gh": gh, "zone": zone}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: Optional[str], week_start: date, gh: Optional[str], zone: Optional[str]) -> int:
    if not cursor:
        return 0
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if value.get("week") != week_start.isoformat() or value.get("gh") != gh or value.get("zone") != zone:
            raise ValueError("cursor thuộc bộ lọc khác")
        offset = value.get("offset")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset không hợp lệ")
        return offset
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="cursor không hợp lệ") from exc


@router.get("/weekly")
def weekly_irrigation_analytics(
    request: Request,
    week_start: Optional[date] = None,
    gh: Optional[str] = None,
    zone: Optional[str] = None,
):
    _require_analytics_reader(request)
    filters = _filters(week_start, gh, zone)
    try:
        report, _runs = _adapter().build_report(*filters)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=f"Nguồn dữ liệu phân tích không sẵn sàng: {exc}") from exc
    return report


@router.get("/runs")
def irrigation_analytics_runs(
    request: Request,
    week_start: Optional[date] = None,
    gh: Optional[str] = None,
    zone: Optional[str] = None,
    limit: int = Query(20, ge=1, le=MAX_RUN_PAGE_LIMIT),
    cursor: Optional[str] = None,
):
    _require_analytics_reader(request)
    filters = _filters(week_start, gh, zone)
    offset = _decode_cursor(cursor, *filters)
    try:
        report, runs = _adapter().build_report(*filters)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=f"Nguồn dữ liệu phân tích không sẵn sàng: {exc}") from exc
    items = runs[offset:offset + limit]
    next_offset = offset + len(items)
    next_cursor = _encode_cursor(next_offset, *filters) if next_offset < len(runs) else None
    return {
        "items": items,
        "next_cursor": next_cursor,
        "total": len(runs),
        "week_start": report["week_start"],
        "week_end": report["week_end"],
        "timezone": report["timezone"],
        "filters": report["filters"],
        "criteria": report["criteria"],
        "data_quality": report["data_quality"],
    }
