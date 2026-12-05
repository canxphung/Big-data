"""Bọc bản tin MQTT thành Kafka record (raw envelope v1).

Bridge không validate nghiệp vụ: payload được giữ nguyên từng byte (text UTF-8, hoặc base64
nếu không phải UTF-8) để bronze lưu được cả JSON hỏng. Bridge chỉ parse đủ để chọn key:
`device_id` trong payload nếu hợp lệ, nếu không thì suy từ MQTT topic. Spark chịu trách nhiệm
kiểm tra schema, khoảng giá trị, trùng và trễ.

Định dạng: packages/contracts/schemas/raw_envelope.v1.schema.json (ADR-0002).
"""
import base64
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

ENVELOPE_VERSION = 1

# Cùng pattern với `device_id` trong packages/contracts/schemas/sensor_event.v1.schema.json.
DEVICE_ID_RE = re.compile(r"^gh[0-9]{2}-(z[0-9]+-)?[a-z0-9_]+$")

# Topic actuator (pump_state.v1 / pump_command_result.v1): key Kafka là `{gh}-{zone}` (ADR-0002).
ACTUATOR_TOPIC_RE = re.compile(r"^greenhouse/([^/+#]+)/([^/+#]+)/actuator/pump/(state|result)$")

# Payload quá lớn chỉ giữ phần đầu (base64) cùng sha256 và kích thước gốc, để vẫn có dấu vết
# trong bronze thay vì làm Kafka từ chối record (mặc định broker nhận tối đa ~1 MB).
PREVIEW_BYTES = 1024

INVALID_UTF8 = "invalid_utf8"
INVALID_JSON = "invalid_json"
NOT_OBJECT = "not_object"
PAYLOAD_TOO_LARGE = "payload_too_large"

KEY_FROM_PAYLOAD = "payload"
KEY_FROM_TOPIC = "topic"
KEY_IS_TOPIC = "mqtt_topic"


@dataclass(frozen=True)
class Envelope:
    key: bytes
    value: bytes
    parse_error: Optional[str]
    key_source: str


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def topic_device_id(topic: str, greenhouse_scope_key: str) -> Optional[str]:
    """`greenhouse/{gh}/{zone}/sensor/{type}` → `{gh}-{zone}-{type}`; scope nhà kính → `{gh}-{type}`."""
    parts = topic.split("/")
    if len(parts) != 5 or parts[0] != "greenhouse" or parts[3] != "sensor" or not all(parts):
        return None
    gh, zone, sensor_type = parts[1], parts[2], parts[4]
    if zone == greenhouse_scope_key:
        return f"{gh}-{sensor_type}"
    return f"{gh}-{zone}-{sensor_type}"


def actuator_key(topic: str) -> Optional[str]:
    """`greenhouse/{gh}/{zone}/actuator/pump/{state|result}` → `{gh}-{zone}`; topic khác → None."""
    match = ACTUATOR_TOPIC_RE.match(topic)
    return f"{match.group(1)}-{match.group(2)}" if match else None


def _reject_constant(name: str):
    # NaN/Infinity không phải JSON chuẩn (RFC 8259); json.loads mặc định lại chấp nhận.
    raise ValueError(f"non-standard JSON constant {name}")


def _payload_device_id(text: str):
    """Trả (device_id hoặc None, parse_error hoặc None)."""
    try:
        obj = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return None, INVALID_JSON
    if not isinstance(obj, dict):
        return None, NOT_OBJECT
    candidate = obj.get("device_id")
    if isinstance(candidate, str) and DEVICE_ID_RE.match(candidate):
        return candidate, None
    return None, None


def build_envelope(topic: str, payload: bytes, *, qos: int, retain: bool, dup: bool,
                   ingest_time: datetime, ingest_channel: str, bridge_id: str,
                   greenhouse_scope_key: str, max_payload_bytes: int) -> Envelope:
    parse_error: Optional[str] = None
    device_id: Optional[str] = None
    truncated = len(payload) > max_payload_bytes

    if truncated:
        parse_error = PAYLOAD_TOO_LARGE
        encoding, body = "base64", base64.b64encode(payload[:PREVIEW_BYTES]).decode("ascii")
    else:
        try:
            body = payload.decode("utf-8")
            encoding = "text"
        except UnicodeDecodeError:
            parse_error = INVALID_UTF8
            encoding, body = "base64", base64.b64encode(payload).decode("ascii")
        if parse_error is None:
            device_id, parse_error = _payload_device_id(body)

    zone_key = actuator_key(topic)
    if zone_key is not None:
        # Payload actuator không có device_id; key theo zone để compaction giữ trạng thái mới nhất mỗi zone.
        key, key_source = zone_key, KEY_FROM_TOPIC
    elif device_id is not None:
        key, key_source = device_id, KEY_FROM_PAYLOAD
    else:
        derived = topic_device_id(topic, greenhouse_scope_key)
        key, key_source = (derived, KEY_FROM_TOPIC) if derived else (topic, KEY_IS_TOPIC)

    doc = {
        "envelope_version": ENVELOPE_VERSION,
        "ingest_time": iso_utc(ingest_time),
        "ingest_channel": ingest_channel,
        "bridge_id": bridge_id,
        "mqtt_topic": topic,
        "mqtt_qos": qos,
        "mqtt_retain": bool(retain),
        "mqtt_dup": bool(dup),
        "key": key,
        "key_source": key_source,
        "parse_error": parse_error,
        "payload_encoding": encoding,
        "payload_bytes": len(payload),
        "payload_truncated": truncated,
        "payload": body,
    }
    if truncated:
        doc["payload_sha256"] = hashlib.sha256(payload).hexdigest()
    value = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return Envelope(key=key.encode("utf-8"), value=value, parse_error=parse_error, key_source=key_source)


def decode_payload(doc: dict) -> bytes:
    """Lấy lại đúng byte payload gốc từ envelope (dùng cho Spark/test/verify)."""
    if doc["payload_encoding"] == "base64":
        return base64.b64decode(doc["payload"])
    return doc["payload"].encode("utf-8")
