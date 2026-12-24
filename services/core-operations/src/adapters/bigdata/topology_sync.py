"""Đồng bộ danh sách nhà kính/khu vực mới và trạng thái tạm ngừng xuống simulator qua MQTT.

Publish một bản tin **retained** (QoS 1) lên `sim/topology/config`:
- Simulator đang chạy nhận ngay và tự tạo node/bơm/cảm biến mới (hoặc tạm ngừng/mở lại zone).
- Khi simulator restart, Mosquitto (persistence bật) giao lại bản tin retained nên không mất cấu hình.
- Nếu `SIM_TOPOLOGY_SYNC` tắt hoặc Mosquitto chưa sẵn sàng, thay đổi trong Redis vẫn giữ nguyên và API
  trả rõ `simulator_sync.status` = `skipped` hoặc `failed` (không báo đồng bộ giả).
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict

logger = logging.getLogger(__name__)

TOPOLOGY_TOPIC = "sim/topology/config"


def sync_enabled() -> bool:
    return os.getenv("SIM_TOPOLOGY_SYNC", "").strip().lower() in ("true", "1", "on", "yes")


def publish_topology_config(payload: Dict[str, Any]) -> None:
    try:
        import paho.mqtt.client as mqtt
    except ImportError as exc:
        raise RuntimeError("Thiếu thư viện MQTT (paho-mqtt)") from exc

    host = os.getenv("MQTT_HOST", "mosquitto").strip() or "mosquitto"
    port = int(os.getenv("MQTT_PORT", "1883"))

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
    client.connect_timeout = 3
    username = os.getenv("MQTT_USERNAME") or None
    password = os.getenv("MQTT_PASSWORD") or None
    if username:
        client.username_pw_set(username, password)
    deadline = time.monotonic() + 6
    accepted = False

    def on_publish(_client, _userdata, _mid, reason_code, _properties):
        nonlocal accepted
        accepted = reason_code.value == 0

    client.on_publish = on_publish

    def step():
        if time.monotonic() >= deadline or client.loop(timeout=0.2) != mqtt.MQTT_ERR_SUCCESS:
            raise TimeoutError("MQTT không phản hồi")

    try:
        client.connect(host, port=port)
        while not client.is_connected():
            step()
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        info = client.publish(TOPOLOGY_TOPIC, body, qos=1, retain=True)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise OSError("Không gửi được cấu hình topology lên MQTT")
        while not info.is_published():
            step()
        if not accepted:
            raise OSError("Broker MQTT từ chối bản tin topology")
    finally:
        client.disconnect()


def sync_topology(registry) -> Dict[str, Any]:
    """Đẩy snapshot retained hiện tại của registry xuống Mosquitto; không ném lỗi ra ngoài caller."""
    payload = registry.build_topology_sync_payload()
    if not sync_enabled():
        return {
            "status": "skipped",
            "topic": TOPOLOGY_TOPIC,
            "message": "Đồng bộ tự động tới simulator đang tắt (SIM_TOPOLOGY_SYNC).",
            "updated_at": payload["updated_at"],
        }
    try:
        publish_topology_config(payload)
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        logger.warning("Không đồng bộ được topology lên MQTT: %s", exc)
        return {
            "status": "failed",
            "topic": TOPOLOGY_TOPIC,
            "message": "Đã lưu thay đổi, nhưng chưa gửi được cấu hình sang simulator qua MQTT.",
            "updated_at": payload["updated_at"],
        }
    return {
        "status": "synced",
        "topic": TOPOLOGY_TOPIC,
        "message": "Đã gửi cấu hình retained sang simulator qua MQTT.",
        "updated_at": payload["updated_at"],
    }
