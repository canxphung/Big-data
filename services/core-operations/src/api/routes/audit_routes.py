"""API nhật ký điều khiển bơm và xuất CSV (chỉ admin/manager qua kênh đã xác thực)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from redis import RedisError

from src.adapters.bigdata.pump_audit import (
    DEFAULT_EXPORT_MAX_ROWS,
    LOCAL_TZ,
    MAX_PAGE_LIMIT,
    PumpAuditStore,
    VALID_ACTIONS,
    VALID_SOURCES,
    VALID_STATUSES,
)
from src.adapters.bigdata.pump_commands import GREENHOUSE_ID_RE, ZONE_ID_RE
from src.api.audit_auth import allowed_audit_roles, extract_verified_identity
from src.core.ports import DependencyUnavailable
from src.infrastructure import get_service_factory

router = APIRouter()
DEPENDENCY_ERRORS = (DependencyUnavailable, RedisError)
DEFAULT_WINDOW_DAYS = 7


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _require_audit_reader(request: Request):
    identity = extract_verified_identity(request.headers)
    if identity is None:
        raise HTTPException(status_code=401, detail="Yêu cầu xác thực hợp lệ để xem nhật ký điều khiển.")
    if identity.role not in allowed_audit_roles():
        raise HTTPException(status_code=403, detail="Chỉ quản trị viên hoặc quản lý mới được xem nhật ký điều khiển.")
    return identity


def _validate_filters(
    gh: Optional[str],
    zone: Optional[str],
    user_id: Optional[str],
    start: Optional[datetime],
    end: Optional[datetime],
    source: Optional[str],
    action: Optional[str],
    status: Optional[str],
):
    if gh is not None and gh != "" and not GREENHOUSE_ID_RE.match(gh):
        raise HTTPException(status_code=400, detail="gh phải có dạng ghNN")
    if zone is not None and zone != "" and not ZONE_ID_RE.match(zone):
        raise HTTPException(status_code=400, detail="zone phải có dạng zN")
    if user_id is not None and len(user_id) > 128:
        raise HTTPException(status_code=400, detail="user_id quá dài")
    if source is not None and source != "" and source not in VALID_SOURCES:
        raise HTTPException(status_code=400, detail=f"source phải là một trong {', '.join(VALID_SOURCES)}")
    if action is not None and action != "" and action not in VALID_ACTIONS:
        raise HTTPException(status_code=400, detail=f"action phải là một trong {', '.join(VALID_ACTIONS)}")
    if status is not None and status != "" and status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"status phải là một trong {', '.join(VALID_STATUSES)}")

    now = datetime.now(timezone.utc)
    resolved_end = end or now
    resolved_start = start or (resolved_end - timedelta(days=DEFAULT_WINDOW_DAYS))
    if resolved_start.tzinfo is None or resolved_end.tzinfo is None:
        raise HTTPException(status_code=400, detail="from và to phải có timezone")
    return {
        "gh": gh or None,
        "zone": zone or None,
        "user_id": (user_id or "").strip() or None,
        "start": resolved_start.astimezone(timezone.utc),
        "end": resolved_end.astimezone(timezone.utc),
        "source": source or None,
        "action": action or None,
        "status": status or None,
    }


def _audit_store() -> PumpAuditStore:
    redis = get_service_factory().create_redis_client().redis
    return PumpAuditStore(redis, register_scripts=False)


@router.get("")
def list_audit_log(
    request: Request,
    gh: Optional[str] = None,
    zone: Optional[str] = None,
    user_id: Optional[str] = None,
    start: Optional[datetime] = Query(None, alias="from"),
    end: Optional[datetime] = Query(None, alias="to"),
    source: Optional[str] = None,
    action: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=MAX_PAGE_LIMIT),
    cursor: Optional[str] = None,
):
    """Lịch sử yêu cầu điều khiển bơm và lần chạy thực tế trong `[from, to)`, mới nhất trước."""
    _require_audit_reader(request)
    filters = _validate_filters(gh, zone, user_id, start, end, source, action, status)
    try:
        items, next_cursor = _audit_store().query(**filters, limit=limit, cursor=cursor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=f"Redis không sẵn sàng: {exc}")
    return {
        "items": items,
        "next_cursor": next_cursor,
        "from": _iso(filters["start"]),
        "to": _iso(filters["end"]),
        "timezone": LOCAL_TZ,
    }


@router.get("/export")
def export_audit_log_csv(
    request: Request,
    gh: Optional[str] = None,
    zone: Optional[str] = None,
    user_id: Optional[str] = None,
    start: Optional[datetime] = Query(None, alias="from"),
    end: Optional[datetime] = Query(None, alias="to"),
    source: Optional[str] = None,
    action: Optional[str] = None,
    status: Optional[str] = None,
):
    """Xuất CSV toàn bộ kết quả đã lọc trên mọi trang (UTF-8 BOM, chống formula injection)."""
    _require_audit_reader(request)
    filters = _validate_filters(gh, zone, user_id, start, end, source, action, status)
    try:
        payload = _audit_store().export_csv(**filters, max_rows=DEFAULT_EXPORT_MAX_ROWS, tz_name=LOCAL_TZ)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=f"Redis không sẵn sàng: {exc}")
    return Response(
        content=payload.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="audit-log.csv"',
            "Cache-Control": "no-store",
        },
    )
