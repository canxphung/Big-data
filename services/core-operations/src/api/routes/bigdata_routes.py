"""API Big Data (packages/contracts/openapi/bigdata-api.yaml, ADR-0002, ADR-0003).

Đọc: catalog, danh sách zone (Redis), giá trị mới nhất mỗi zone (Redis, Spark Q5), lịch sử (Cassandra,
Spark Q2), aggregate 1 phút (Q3), cảnh báo (Q4), thống kê ngày (batch B1, ADR-0005), metrics pipeline (Redis,
driver Spark). Điều khiển bơm:

POST trả 202 khi lệnh đã vào hàng đợi Kafka; trạng thái thật (`applied`, `rejected`, `expired`,
`failed`) xem ở GET /commands/{command_id}, cập nhật theo phản hồi của thiết bị. Lệnh qua API là
thao tác thủ công (`actor = user`, ưu tiên cao nhất). `Idempotency-Key` cho phép gửi lại an toàn.
Qua gateway, POST cần role trong CORE_WRITE_ROLES.
"""
import os
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from redis import RedisError

from config.sensor_catalog import SENSOR_CATALOG
from src.adapters.bigdata.actuator_feedback import pump_state_key
from src.adapters.bigdata.cassandra_daily_stats import MAX_DAYS
from src.adapters.bigdata.cassandra_readings import MAX_PAGE_LIMIT
from src.adapters.bigdata.pipeline_metrics_reader import read_pipeline_metrics
from src.adapters.bigdata.pump_commands import (DEFAULT_CORE_ZONES, GREENHOUSE_ID_RE, MAX_DURATION_S, ZONE_ID_RE,
                                                PumpCommandConflict, PumpCommandError, control_mode, parse_zones)
from src.adapters.bigdata.redis_latest_repository import latest_key
from src.api.audit_auth import extract_verified_identity
from src.core.ports import DependencyUnavailable
from src.infrastructure import get_service_factory

router = APIRouter()

# Repository Redis gọi thẳng client, không bọc lỗi: Redis mất kết nối/timeout là RedisError. Cả hai là phụ thuộc
# không sẵn sàng → 503, không phải lỗi 500 của server.
DEPENDENCY_ERRORS = (DependencyUnavailable, RedisError)

SENSORS = {s["sensor_type"]: s for s in SENSOR_CATALOG["sensors"]}
ZONE_SENSORS = [name for name, s in SENSORS.items() if s["scope"] == "zone"]
# Zone coi là stale khi không cảm biến nào gửi trong ngưỡng nhỏ nhất của catalog (cảm biến nhanh nhất).
ZONE_STALE_AFTER_S = min(SENSORS[name]["stale_after_s"] for name in ZONE_SENSORS)
LOCAL_TZ = SENSOR_CATALOG["topology"]["timezone"]


def _iso(moment: Optional[datetime]) -> Optional[str]:
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _check_ids(gh: str, zone: Optional[str]) -> None:
    if not GREENHOUSE_ID_RE.match(gh):
        raise HTTPException(status_code=400, detail="gh phải có dạng ghNN")
    if zone is not None and not ZONE_ID_RE.match(zone):
        raise HTTPException(status_code=400, detail="zone phải có dạng zN")


def _zone_order(zone_id: str):
    return (0, int(zone_id[1:])) if zone_id[1:].isdigit() else (1, zone_id)


@router.get("/catalog")
def catalog():
    return SENSOR_CATALOG


@router.get("/zones")
def zones():
    """Nhà kính và zone đã gửi dữ liệu (Redis `gh:{gh}:active_zones`), kèm lần cuối thấy và cờ stale."""
    try:
        redis = get_service_factory().create_redis_client().redis
        now = datetime.now(timezone.utc)
        greenhouses = []
        for key in sorted(redis.scan_iter(match="gh:*:active_zones")):
            gh = key.split(":")[1]
            zone_ids = sorted(redis.smembers(key), key=_zone_order)
            pipe = redis.pipeline(transaction=False)
            for zone_id in zone_ids:
                for sensor in ZONE_SENSORS:
                    pipe.hget(latest_key(gh, zone_id, sensor), "event_time")
            stamps = pipe.execute()
            zone_list = []
            for i, zone_id in enumerate(zone_ids):
                seen = [s for s in stamps[i * len(ZONE_SENSORS):(i + 1) * len(ZONE_SENSORS)] if s]
                last_seen = max(seen) if seen else None  # định dạng cố định: so sánh chuỗi = so sánh thời gian
                age = (now - datetime.fromisoformat(last_seen.replace("Z", "+00:00"))).total_seconds() if last_seen else None
                zone_list.append({"zone_id": zone_id, "last_seen": last_seen,
                                  "is_stale": age is None or age > ZONE_STALE_AFTER_S})
            greenhouses.append({"greenhouse_id": gh, "zones": zone_list})
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"greenhouses": greenhouses, "stale_after_s": ZONE_STALE_AFTER_S, "server_time": _iso(now)}


@router.get("/zones/{gh}/{zone}/latest")
def zone_latest(gh: str, zone: str):
    """Giá trị mới nhất của 9 cảm biến zone và water_level của nhà kính (scope gốc được giữ)."""
    _check_ids(gh, zone)
    try:
        repo = get_service_factory().create_time_series_repository()
        now = datetime.now(timezone.utc)
        readings = {}
        for sensor, definition in SENSORS.items():
            point = repo.get_latest(gh, zone, sensor)
            if point is None:
                readings[sensor] = None
                continue
            age = (now - point.event_time).total_seconds()
            readings[sensor] = {
                "value": point.value, "unit": point.unit, "status": point.status, "quality": point.quality,
                "scope": definition["scope"], "event_time": _iso(point.event_time), "served_at": _iso(point.served_at),
                "source": point.source, "age_s": round(age, 3), "is_stale": age > definition["stale_after_s"],
            }
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"greenhouse_id": gh, "zone_id": zone, "readings": readings, "server_time": _iso(now)}


@router.get("/readings")
def readings(gh: str, sensor_type: str, start: datetime = Query(..., alias="from"), end: datetime = Query(..., alias="to"),
             zone: Optional[str] = None, limit: int = Query(500, ge=1, le=MAX_PAGE_LIMIT), cursor: Optional[str] = None):
    """Điểm đo thô từ Cassandra trong [from, to), mới nhất trước, phân trang bằng cursor (tối đa 7 ngày)."""
    _check_ids(gh, zone)
    definition = SENSORS.get(sensor_type)
    if definition is None:
        raise HTTPException(status_code=400, detail=f"sensor_type phải là một trong {', '.join(SENSORS)}")
    greenhouse_scope = definition["scope"] == "greenhouse"
    try:
        page = get_service_factory().create_time_series_repository().query_readings(
            gh, None if greenhouse_scope else zone, sensor_type, start, end, limit, cursor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {
        "greenhouse_id": gh,
        "zone_id": None if greenhouse_scope else zone,
        "sensor_type": sensor_type,
        "unit": definition["unit"],
        "items": [{"event_time": _iso(p.event_time), "value": p.value, "status": p.status, "quality": p.quality,
                   "source": p.source, "message_id": p.message_id} for p in page.points],
        "next_cursor": page.next_cursor,
    }


@router.get("/aggregates")
def aggregates(gh: str, sensor_type: str, start: datetime = Query(..., alias="from"),
               end: datetime = Query(..., alias="to"), zone: Optional[str] = None,
               limit: int = Query(500, ge=1, le=2000), cursor: Optional[str] = None):
    """Cửa sổ 1 phút đã chốt (Spark Q3) có window_start trong [from, to), mới nhất trước, tối đa 31 ngày."""
    _check_ids(gh, zone)
    definition = SENSORS.get(sensor_type)
    if definition is None:
        raise HTTPException(status_code=400, detail=f"sensor_type phải là một trong {', '.join(SENSORS)}")
    greenhouse_scope = definition["scope"] == "greenhouse"
    try:
        items, next_cursor = get_service_factory().create_aggregates_repository().query(
            gh, sensor_type, start, end, None if greenhouse_scope else zone, limit, cursor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"greenhouse_id": gh, "sensor_type": sensor_type, "zone_id": None if greenhouse_scope else zone,
            "unit": definition["unit"], "window_s": 60, "final_only": True, "items": items, "next_cursor": next_cursor}


@router.get("/alerts")
def alerts(gh: str, start: Optional[datetime] = Query(None, alias="from"), end: Optional[datetime] = Query(None, alias="to"),
           severity: Optional[str] = None, rule: Optional[str] = None, status: str = "all",
           limit: int = Query(100, ge=1, le=2000), cursor: Optional[str] = None):
    """Cảnh báo (Spark Q4) bắt đầu trong [from, to), mới nhất trước. Mặc định 7 ngày gần nhất, tối đa 31 ngày.
    Khoảng thời gian áp dụng cho lúc bắt đầu episode: cảnh báo còn mở nhưng bắt đầu trước `from` không có trong kết quả.
    severity: warning|critical; rule: threshold|out_of_range|stuck_sensor|device_silent|pump_no_flow|leak;
    status: all|active|resolved. Kiểm ở repository, giá trị sai → 400."""
    _check_ids(gh, None)
    end = end or datetime.now(timezone.utc)
    start = start or end - timedelta(days=7)
    try:
        items, next_cursor = get_service_factory().create_alerts_repository().query(
            gh, start, end, severity, rule, status, limit, cursor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"greenhouse_id": gh, "from": _iso(start), "to": _iso(end), "alerts": items, "next_cursor": next_cursor}


@router.get("/daily-stats")
def daily_stats(gh: str, sensor_type: str, zone: Optional[str] = None, days: int = Query(7, ge=1, le=MAX_DAYS),
                from_day: Optional[date] = Query(None, alias="from"), to_day: Optional[date] = Query(None, alias="to")):
    """Thống kê ngày (batch B1) theo ngày địa phương: `days` ngày gần nhất tính cả hôm nay, hoặc [from, to]."""
    _check_ids(gh, zone)
    definition = SENSORS.get(sensor_type)
    if definition is None:
        raise HTTPException(status_code=400, detail=f"sensor_type phải là một trong {', '.join(SENSORS)}")
    if (from_day is None) != (to_day is None):
        raise HTTPException(status_code=400, detail="from và to phải đi cùng nhau")
    if from_day is None:
        to_day = datetime.now(ZoneInfo(LOCAL_TZ)).date()
        from_day = to_day - timedelta(days=days - 1)
    greenhouse_scope = definition["scope"] == "greenhouse"
    try:
        stats = get_service_factory().create_daily_stats_repository().query(
            gh, sensor_type, from_day, to_day, None if greenhouse_scope else zone)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"greenhouse_id": gh, "sensor_type": sensor_type, "zone_id": None if greenhouse_scope else zone,
            "unit": definition["unit"], "period_s": definition["period_s"], "timezone": LOCAL_TZ, "dataset": "live",
            "from_day": from_day.isoformat(), "to_day": to_day.isoformat(), "stats": stats}


@router.get("/pipeline/metrics")
def pipeline_metrics():
    """Metrics cửa sổ 1 phút do driver Spark ghi vào Redis; `status` stale khi lần ghi cuối quá 30 s."""
    try:
        redis = get_service_factory().create_redis_client().redis
        now = datetime.now(timezone.utc)
        body = read_pipeline_metrics(redis, now)
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=f"Redis không sẵn sàng: {exc}")
    body["server_time"] = _iso(now)
    return body


DEFAULT_DURATION_S = 60  # OpenAPI: duration_s default 60


class PumpRequest(BaseModel):
    duration_s: int = Field(DEFAULT_DURATION_S, ge=1, le=MAX_DURATION_S)


@router.post("/zones/{gh}/{zone}/pump/{action}", status_code=202)
def control_pump(gh: str, zone: str, action: str, request: Request, body: Optional[PumpRequest] = Body(None),
                 idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    if action not in ("on", "off"):
        raise HTTPException(status_code=400, detail="action phải là on hoặc off")
    duration_s = (body.duration_s if body else DEFAULT_DURATION_S) if action == "on" else None
    identity = extract_verified_identity(request.headers)
    audit_kwargs = {"audit_source": "web", "audit_user_id": identity.user_id} if identity is not None else {}
    try:
        service = get_service_factory().create_pump_command_service()
        result = service.send(
            gh, zone, action, duration_s, actor="user", idempotency_key=idempotency_key, **audit_kwargs,
        )
    except PumpCommandError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except PumpCommandConflict as exc:
        raise HTTPException(status_code=409, detail=exc.detail())
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    # Gửi lại cùng Idempotency-Key: trả lệnh cũ với trạng thái hiện tại, không tạo lệnh mới.
    return JSONResponse(status_code=200, content=result) if result.get("replayed") else result


@router.get("/commands/{command_id}")
def command_status(command_id: str):
    try:
        command = get_service_factory().command_status_reader().get(command_id)
    except DEPENDENCY_ERRORS as exc:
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
    except DEPENDENCY_ERRORS as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    state = {k.decode() if isinstance(k, bytes) else k: v.decode() if isinstance(v, bytes) else v for k, v in raw.items()}
    return {
        "greenhouse_id": gh,
        "zone_id": zone,
        "state": state.get("state"),  # None: chưa có xác nhận nào từ thiết bị
        "command_id": state.get("command_id") or None,
        "event_time": state.get("event_time"),
        # PUMP_CORE_ZONES: zone có thiết bị không tự tưới; Compose lấy cùng giá trị SIM_PRIMARY_ZONES của simulator.
        "mode": control_mode(gh, zone, parse_zones(os.getenv("PUMP_CORE_ZONES", DEFAULT_CORE_ZONES))),
        "control": control,
    }
