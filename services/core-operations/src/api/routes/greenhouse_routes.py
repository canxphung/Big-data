"""API quản lý nhà kính và khu vực (admin tạo/sửa/tạm ngừng/đồng bộ simulator).

Đọc: mọi người dùng đã xác thực qua gateway đều xem được danh sách đã ghép với telemetry live.
Ghi và đồng bộ simulator: chỉ `admin` qua kênh đã xác thực (`extract_verified_identity`).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from redis import RedisError

from config.sensor_catalog import SENSOR_CATALOG
from src.adapters.bigdata.greenhouse_registry import (
    MAX_CROP_LEN,
    MAX_NAME_LEN,
    MAX_NOTES_LEN,
    RegistryConflict,
    RegistryError,
    RegistryNotFound,
    RegistryStale,
)
from src.adapters.bigdata.topology_sync import sync_enabled, sync_topology
from src.api.audit_auth import extract_verified_identity
from src.core.ports import DependencyUnavailable
from src.infrastructure import get_service_factory

router = APIRouter()

DEPENDENCY_ERRORS = (DependencyUnavailable, RedisError)
SENSORS = {s["sensor_type"]: s for s in SENSOR_CATALOG["sensors"]}
ZONE_SENSORS = [name for name, s in SENSORS.items() if s["scope"] == "zone"]
ZONE_STALE_AFTER_S = min(SENSORS[name]["stale_after_s"] for name in ZONE_SENSORS)
WATER_LEVEL_STALE_AFTER_S = SENSORS["water_level"]["stale_after_s"]


def _require_admin(request: Request):
    identity = extract_verified_identity(request.headers)
    if identity is None:
        raise HTTPException(status_code=401, detail="Yêu cầu xác thực hợp lệ để quản lý nhà kính.")
    if identity.role != "admin":
        raise HTTPException(status_code=403, detail="Chỉ quản trị viên mới được quản lý nhà kính và khu vực.")
    return identity


class GreenhouseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    greenhouse_id: Optional[str] = None
    name: str = ""
    description: str = ""


class GreenhouseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = None
    description: Optional[str] = None
    # `revision` thấy khi mở form; người khác đã lưu sau đó thì trả 409 thay vì ghi đè. Bỏ trống: không kiểm tra.
    expected_revision: Optional[int] = Field(default=None, ge=0)


class ZoneCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    zone_id: Optional[str] = None
    name: str
    crop_type: str = ""
    notes: str = ""


class ZoneUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = None
    crop_type: Optional[str] = None
    notes: Optional[str] = None
    paused: Optional[bool] = None
    expected_revision: Optional[int] = Field(default=None, ge=0)


@router.get("")
def list_greenhouses():
    """Danh sách nhà kính và khu vực kèm metadata, trạng thái kết nối và thống kê tổng."""
    try:
        factory = get_service_factory()
        redis = factory.create_redis_client().redis
        registry = factory.create_greenhouse_registry()
        now = datetime.now(timezone.utc)
        body = registry.build_merged_overview(
            redis,
            now=now,
            zone_stale_after_s=ZONE_STALE_AFTER_S,
            zone_sensors=ZONE_SENSORS,
            water_level_stale_after_s=WATER_LEVEL_STALE_AFTER_S,
        )
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    body["simulator_sync_enabled"] = sync_enabled()
    body["limits"] = {
        "name": MAX_NAME_LEN,
        "crop_type": MAX_CROP_LEN,
        "notes": MAX_NOTES_LEN,
    }
    return body


@router.post("", status_code=201)
def create_greenhouse(body: GreenhouseCreate, request: Request):
    _require_admin(request)
    try:
        factory = get_service_factory()
        redis = factory.create_redis_client().redis
        registry = factory.create_greenhouse_registry()
        record = registry.create_greenhouse(
            greenhouse_id=body.greenhouse_id,
            name=body.name,
            description=body.description,
            redis=redis,
        )
        sync_result = sync_topology(registry)
    except RegistryError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RegistryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"greenhouse": record, "simulator_sync": sync_result}


@router.patch("/{gh}")
def update_greenhouse(gh: str, body: GreenhouseUpdate, request: Request):
    _require_admin(request)
    if body.name is None and body.description is None:
        raise HTTPException(status_code=400, detail="Cần ít nhất một trường để cập nhật")
    try:
        factory = get_service_factory()
        redis = factory.create_redis_client().redis
        registry = factory.create_greenhouse_registry()
        record = registry.update_greenhouse(gh, name=body.name, description=body.description,
                                            expected_revision=body.expected_revision, redis=redis)
    except RegistryError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RegistryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RegistryStale as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"greenhouse": record}


@router.post("/{gh}/zones", status_code=201)
def create_zone(gh: str, body: ZoneCreate, request: Request):
    _require_admin(request)
    try:
        factory = get_service_factory()
        redis = factory.create_redis_client().redis
        registry = factory.create_greenhouse_registry()
        zone = registry.create_zone(
            gh,
            zone_id=body.zone_id,
            name=body.name,
            crop_type=body.crop_type,
            notes=body.notes,
            redis=redis,
        )
        sync_result = sync_topology(registry)
    except RegistryError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RegistryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RegistryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"zone": zone, "simulator_sync": sync_result}


@router.patch("/{gh}/zones/{zone}")
def update_zone(gh: str, zone: str, body: ZoneUpdate, request: Request):
    _require_admin(request)
    if all(v is None for v in (body.name, body.crop_type, body.notes, body.paused)):
        raise HTTPException(status_code=400, detail="Cần ít nhất một trường để cập nhật")
    try:
        factory = get_service_factory()
        redis = factory.create_redis_client().redis
        registry = factory.create_greenhouse_registry()
        updated, paused_changed = registry.update_zone(
            gh,
            zone,
            name=body.name,
            crop_type=body.crop_type,
            notes=body.notes,
            paused=body.paused,
            expected_revision=body.expected_revision,
            redis=redis,
        )
        sync_result = sync_topology(registry) if paused_changed else None
    except RegistryError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RegistryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RegistryStale as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    response = {"zone": updated}
    if sync_result is not None:
        response["simulator_sync"] = sync_result
    return response


@router.post("/sync-simulator")
def sync_simulator(request: Request):
    """Gửi lại toàn bộ snapshot topology (nhà kính/zone mới và zone tạm ngừng) sang simulator."""
    _require_admin(request)
    try:
        registry = get_service_factory().create_greenhouse_registry()
        result = sync_topology(registry)
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"simulator_sync": result}
