from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from src.api.dependencies import get_service
from src.core.catalog import (
    get_all_sensor_types,
    get_catalog,
    is_valid_sensor_type,
    load_plant_profiles,
    normalize_sensor_type,
)
from src.core.greenhouse_ai_service import GreenhouseAIService
from src.database import get_db_session
from src.database.sensor_data import SensorData

router = APIRouter()


class SensorDataRequest(BaseModel):
    """Payload for submitting 10-sensor readings (accepts legacy light_level alias)."""

    greenhouse_id: str = "gh01"
    zone_id: Optional[str] = "z1"
    temperature: Optional[float] = None
    humidity: Optional[float] = None
    light: Optional[float] = None
    light_level: Optional[float] = None
    soil_moisture: Optional[float] = None
    co2: Optional[float] = None
    soil_temperature: Optional[float] = None
    soil_ph: Optional[float] = None
    soil_ec: Optional[float] = None
    water_level: Optional[float] = None
    water_flow: Optional[float] = None
    pump_state: Optional[str] = None
    source: Optional[str] = "api"


class ProcessSensorResult(BaseModel):
    greenhouse_id: str
    zone_id: Optional[str] = None
    decision: Dict[str, Any]
    advisories: List[Dict[str, Any]] = []
    actions_taken: List[str]
    timestamp: str


@router.get("/catalog")
async def get_sensor_catalog():
    catalog = get_catalog()
    return {
        "catalog_version": catalog.get("catalog_version"),
        "topology": catalog.get("topology"),
        "sensors": catalog.get("sensors", []),
        "plant_profiles": load_plant_profiles(),
    }


@router.get("/zones")
async def get_zones_status(
    request: Request,
    service: GreenhouseAIService = Depends(get_service),
):
    auth_header = request.headers.get("Authorization")
    return await service.core_ops_integration.get_zones(auth_header=auth_header)


@router.get("/current")
async def get_current_sensor_data(
    request: Request,
    gh: str = Query("gh01"),
    zone: str = Query("z1"),
    service: GreenhouseAIService = Depends(get_service),
):
    auth_header = request.headers.get("Authorization")
    latest = await service.core_ops_integration.get_zone_latest(gh, zone, auth_header=auth_header)
    if not latest.get("has_data"):
        local_row = service._get_current_sensor_data(gh, zone)
        if any(local_row.get(s) is not None for s in get_all_sensor_types()):
            latest = service._wrap_local_as_latest(gh, zone, local_row)
    return latest


@router.post("/data", response_model=ProcessSensorResult)
async def post_sensor_data(
    data: SensorDataRequest,
    service: GreenhouseAIService = Depends(get_service),
):
    payload = data.model_dump() if hasattr(data, "model_dump") else data.dict()
    if payload.get("light") is None and payload.get("light_level") is not None:
        payload["light"] = payload["light_level"]
    return await service.process_sensor_data(payload)


@router.get("/history")
async def get_sensor_history(
    request: Request,
    gh: str = Query("gh01"),
    zone: str = Query("z1"),
    sensor_type: Optional[str] = Query(None),
    hours: int = Query(24, ge=1, le=720),
    limit: int = Query(500, ge=1, le=2000),
    service: GreenhouseAIService = Depends(get_service),
):
    norm_sensor = None
    if sensor_type:
        norm_sensor = normalize_sensor_type(sensor_type)
        if not is_valid_sensor_type(norm_sensor):
            raise HTTPException(status_code=400, detail=f"Invalid sensor_type: {sensor_type}")

    auth_header = request.headers.get("Authorization")
    end_dt = datetime.now(timezone.utc)
    start_dt = end_dt - timedelta(hours=hours)

    items: List[Dict[str, Any]] = []
    source = "bigdata"

    if norm_sensor:
        items = await service.core_ops_integration.get_readings(
            gh, norm_sensor, start_dt, end_dt, zone=zone, limit=limit, auth_header=auth_header
        )
        if not items:
            aggs = await service.core_ops_integration.get_aggregates(
                gh, norm_sensor, start_dt, end_dt, zone=zone, max_items=limit, auth_header=auth_header
            )
            if aggs:
                source = "bigdata_aggregates"
                items = [
                    {
                        "event_time": a.get("window_start"),
                        "value": a.get("avg"),
                        "min": a.get("min"),
                        "max": a.get("max"),
                        "count": a.get("count"),
                    }
                    for a in aggs
                ]
    else:
        items = await service.core_ops_integration.fetch_sensor_data(
            gh=gh, zone=zone, hours_back=hours, auth_header=auth_header
        )
        items = items[:limit]

    if not items:
        source = "local_db"
        try:
            with get_db_session() as session:
                rows = (
                    session.query(SensorData)
                    .filter(
                        SensorData.greenhouse_id == gh,
                        SensorData.zone_id == zone,
                        SensorData.timestamp >= start_dt,
                        SensorData.timestamp <= end_dt,
                    )
                    .order_by(SensorData.timestamp.desc())
                    .limit(limit)
                    .all()
                )
                for row in rows:
                    d = row.to_sensor_dict()
                    if norm_sensor:
                        val = d.get(norm_sensor)
                        if val is not None:
                            items.append({"event_time": d["timestamp"], "value": val, "source": d["source"]})
                    else:
                        items.append(d)
        except Exception:
            items = []

    return {
        "greenhouse_id": gh,
        "zone_id": zone,
        "sensor_type": norm_sensor,
        "hours": hours,
        "source": source,
        "items": items,
    }
