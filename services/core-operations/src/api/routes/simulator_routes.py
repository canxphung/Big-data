"""Điều khiển kịch bản demo của greenhouse_sim. Gateway kiểm tra quyền ghi vào core."""
import json
import math
import os
import time
from datetime import datetime, timezone
from typing import Literal, get_args

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict
from redis import RedisError

from config.sensor_catalog import SENSOR_CATALOG
from src.adapters.bigdata.pump_commands import GREENHOUSE_ID_RE, ZONE_ID_RE
from src.core.ports import DependencyUnavailable
from src.infrastructure import get_service_factory

router = APIRouter()
TOPIC = "sim/fault/inject"
SENSORS = {s["sensor_type"]: s for s in SENSOR_CATALOG["sensors"] if s["scope"] == "zone"}
# Chỉ cho phép các kịch bản đo lường. Không mở kênh publish MQTT tùy ý.
SCENARIOS = {
    "spike": {"extreme": True},
    "dropout": {"duration_s": 45},
    "stuck": {"duration_s": 720},
}
ScenarioSensor = Literal["temperature", "humidity", "soil_moisture", "soil_temperature", "co2"]


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fault: Literal["spike", "dropout", "stuck"]
    sensor_type: ScenarioSensor = "temperature"


def enabled() -> bool:
    return all(os.getenv(k, "").strip().lower() in ("true", "1", "on", "yes")
               for k in ("SIM_FAULT_UI", "SIM_FAULT_COMMANDS"))


def publish(command: dict) -> None:
    try:
        import paho.mqtt.client as mqtt
    except ImportError as exc:
        raise RuntimeError("Thiếu thư viện MQTT") from exc

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
    client.connect_timeout = 3
    deadline = time.monotonic() + 6
    accepted = False

    def on_publish(_client, _userdata, _mid, reason_code, _properties):
        # Paho đánh dấu đã xong cả khi broker từ chối hoặc báo không có subscriber.
        nonlocal accepted
        accepted = reason_code.value == 0

    client.on_publish = on_publish

    def step():
        if time.monotonic() >= deadline or client.loop(timeout=0.2) != mqtt.MQTT_ERR_SUCCESS:
            raise TimeoutError("MQTT không phản hồi")

    try:
        client.connect("mosquitto", port=1883)
        while not client.is_connected():
            step()
        properties = mqtt.Properties(mqtt.PacketTypes.PUBLISH)
        properties.MessageExpiryInterval = 10
        info = client.publish(TOPIC, json.dumps(command), qos=1, retain=False, properties=properties)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise OSError("Không gửi được lệnh")
        while not info.is_published():
            step()
        if not accepted:
            raise OSError("MQTT không chuyển được lệnh")
    finally:
        client.disconnect()


@router.get("/faults")
def capabilities():
    return {"enabled": enabled(), "scenarios": SCENARIOS,
            "sensor_types": [sensor for sensor in get_args(ScenarioSensor) if sensor in SENSORS]}


@router.post("/faults/{gh}/{zone}", status_code=202)
def inject(gh: str, zone: str, body: Scenario):
    if not enabled():
        raise HTTPException(403, "Chưa bật mô phỏng sự cố từ giao diện.")
    if not GREENHOUSE_ID_RE.fullmatch(gh) or not ZONE_ID_RE.fullmatch(zone):
        raise HTTPException(400, "Mã nhà kính hoặc zone không hợp lệ.")
    sensor = "temperature" if body.fault == "dropout" else body.sensor_type
    if sensor not in SENSORS:
        raise HTTPException(400, "Cảm biến không có trong catalog.")
    try:
        repo = get_service_factory().create_time_series_repository()
        point = repo.get_latest(gh, zone, sensor)
    except (RedisError, DependencyUnavailable) as exc:
        raise HTTPException(503, "Chưa xác minh được nguồn dữ liệu.") from exc
    if (not point or point.source != "simulator" or point.quality != "valid"
            or point.value is None or not math.isfinite(point.value)
            or not 0 <= (datetime.now(timezone.utc) - point.event_time).total_seconds() <= SENSORS[sensor]["stale_after_s"]):
        raise HTTPException(409, "Cần số đo mới và hợp lệ từ simulator của zone này.")
    command = {"greenhouse_id": gh, "zone_id": zone, "fault": body.fault, **SCENARIOS[body.fault]}
    if body.fault != "dropout":
        command["sensor_type"] = sensor
    try:
        publish(command)
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(503, "Chưa nhận xác nhận MQTT. Kiểm tra pipeline trước khi gửi lại.") from exc
    return {"status": "published", "command": command}
