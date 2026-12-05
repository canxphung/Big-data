"""API Big Data cho điều khiển bơm (packages/contracts/openapi/bigdata-api.yaml, ADR-0002).

POST trả 202 khi lệnh đã vào hàng đợi Kafka; trạng thái thật (`applied`, `rejected`, `expired`,
`failed`) xem ở GET /commands/{command_id}, cập nhật theo phản hồi của thiết bị.
Qua gateway, POST cần role trong CORE_WRITE_ROLES.
"""
from typing import Optional

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, Field

from src.adapters.bigdata.pump_commands import MAX_DURATION_S, PumpCommandError
from src.core.ports import DependencyUnavailable
from src.infrastructure import get_service_factory

router = APIRouter()

DEFAULT_DURATION_S = 60  # OpenAPI: duration_s default 60


class PumpRequest(BaseModel):
    duration_s: int = Field(DEFAULT_DURATION_S, ge=1, le=MAX_DURATION_S)


@router.post("/zones/{gh}/{zone}/pump/{action}", status_code=202)
def control_pump(gh: str, zone: str, action: str, body: Optional[PumpRequest] = Body(None)):
    if action not in ("on", "off"):
        raise HTTPException(status_code=400, detail="action phải là on hoặc off")
    duration_s = (body.duration_s if body else DEFAULT_DURATION_S) if action == "on" else None
    try:
        service = get_service_factory().create_pump_command_service()
        return service.send(gh, zone, action, duration_s, actor="user")
    except PumpCommandError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except DependencyUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.get("/commands/{command_id}")
def command_status(command_id: str):
    try:
        command = get_service_factory().command_status_reader().get(command_id)
    except DependencyUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    if command is None:
        raise HTTPException(status_code=404, detail="Không có lệnh này (hoặc đã quá 1 ngày)")
    return command
