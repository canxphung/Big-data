"""API Big Data cho điều khiển bơm (packages/contracts/openapi/bigdata-api.yaml, ADR-0002, ADR-0003).

POST trả 202 khi lệnh đã vào hàng đợi Kafka; trạng thái thật (`applied`, `rejected`, `expired`,
`failed`) xem ở GET /commands/{command_id}, cập nhật theo phản hồi của thiết bị. Lệnh qua API là
thao tác thủ công (`actor = user`, ưu tiên cao nhất). `Idempotency-Key` cho phép gửi lại an toàn.
Qua gateway, POST cần role trong CORE_WRITE_ROLES.
"""
from typing import Optional

from fastapi import APIRouter, Body, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from src.adapters.bigdata.actuator_feedback import pump_state_key
from src.adapters.bigdata.pump_commands import MAX_DURATION_S, PumpCommandConflict, PumpCommandError
from src.core.ports import DependencyUnavailable
from src.infrastructure import get_service_factory

router = APIRouter()

DEFAULT_DURATION_S = 60  # OpenAPI: duration_s default 60


class PumpRequest(BaseModel):
    duration_s: int = Field(DEFAULT_DURATION_S, ge=1, le=MAX_DURATION_S)


@router.post("/zones/{gh}/{zone}/pump/{action}", status_code=202)
def control_pump(gh: str, zone: str, action: str, body: Optional[PumpRequest] = Body(None),
                 idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    if action not in ("on", "off"):
        raise HTTPException(status_code=400, detail="action phải là on hoặc off")
    duration_s = (body.duration_s if body else DEFAULT_DURATION_S) if action == "on" else None
    try:
        service = get_service_factory().create_pump_command_service()
        result = service.send(gh, zone, action, duration_s, actor="user", idempotency_key=idempotency_key)
    except PumpCommandError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except PumpCommandConflict as exc:
        raise HTTPException(status_code=409, detail=exc.detail())
    except DependencyUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    # Gửi lại cùng Idempotency-Key: trả lệnh cũ với trạng thái hiện tại, không tạo lệnh mới.
    return JSONResponse(status_code=200, content=result) if result.get("replayed") else result


@router.get("/commands/{command_id}")
def command_status(command_id: str):
    try:
        command = get_service_factory().command_status_reader().get(command_id)
    except DependencyUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    if command is None:
        raise HTTPException(status_code=404, detail="Không có lệnh này (hoặc đã quá 1 ngày)")
    return command


@router.get("/zones/{gh}/{zone}/pump")
def pump_status(gh: str, zone: str):
    """Trạng thái bơm do thiết bị xác nhận và actor đang giữ quyền điều khiển zone."""
    try:
        reader = get_service_factory().command_status_reader()
        raw = reader.redis.hgetall(pump_state_key(gh, zone)) or {}
        control = reader.control(gh, zone)
    except DependencyUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    state = {k.decode() if isinstance(k, bytes) else k: v.decode() if isinstance(v, bytes) else v for k, v in raw.items()}
    return {
        "greenhouse_id": gh,
        "zone_id": zone,
        "state": state.get("state"),  # None: chưa có xác nhận nào từ thiết bị
        "command_id": state.get("command_id") or None,
        "event_time": state.get("event_time"),
        "control": control,
    }
