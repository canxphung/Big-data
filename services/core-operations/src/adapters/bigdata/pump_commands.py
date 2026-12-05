"""Gửi lệnh bơm `pump_command.v1` qua Kafka và giữ vòng đời lệnh ở Redis `cmd:{command_id}`.

Luồng (ADR-0002): `send` ghi `cmd:{id}` = pending (TTL 1 ngày) rồi produce `iot.actuator.commands`
(key `{gh}-{zone}`) và chờ Kafka xác nhận. Bridge chuyển lệnh xuống MQTT; kết quả
`pump_command_result.v1` về qua `iot.actuator.results` và `ActuatorFeedback` cập nhật `cmd:{id}`.
Trả về thành công chỉ có nghĩa là lệnh đã vào hàng đợi, không phải bơm đã chạy.

Producer đặt `message.timeout.ms` bằng thời gian chờ: lệnh Kafka không nhận kịp sẽ bị librdkafka hủy,
không bị gửi muộn sau khi API đã báo lỗi.
"""
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

from src.core.ports import DependencyUnavailable

logger = logging.getLogger(__name__)

COMMAND_TTL_S = 86400  # redis_keys.json: cmd:{command_id} ttl_seconds
MAX_DURATION_S = 3600  # pump_command.v1
ACTIONS = ("on", "off")
ACTORS = ("user", "schedule", "auto")
GREENHOUSE_ID_RE = re.compile(r"^gh[0-9]{2}$")
ZONE_ID_RE = re.compile(r"^z[0-9]+$")


class PumpCommandError(ValueError):
    """Lệnh không hợp lệ (lỗi của bên gọi, API trả 400)."""


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def command_key(command_id: str) -> str:
    return f"cmd:{command_id}"


def _text(value: Any) -> Any:
    return value.decode("utf-8") if isinstance(value, bytes) else value


def producer_config(bootstrap: str, delivery_timeout_s: float) -> Dict[str, Any]:
    return {
        "bootstrap.servers": bootstrap,
        "client.id": "core-operations-commands",
        "acks": "all",
        "enable.idempotence": True,
        "linger.ms": 0,
        "message.timeout.ms": int(delivery_timeout_s * 1000),
    }


class PumpCommandService:
    def __init__(self, redis, producer, topic: str = "iot.actuator.commands", expires_s: int = 60,
                 delivery_timeout_s: float = 5.0, clock: Callable[[], datetime] = utc_now,
                 new_id: Callable[[], str] = lambda: str(uuid.uuid4())):
        self.redis = redis
        self.producer = producer
        self.topic = topic
        self.expires_s = expires_s
        self.delivery_timeout_s = delivery_timeout_s
        self._clock = clock
        self._new_id = new_id

    def send(self, greenhouse_id: str, zone_id: str, action: str, duration_s: Optional[int] = None,
             actor: str = "user", correlation_id: Optional[str] = None) -> Dict[str, Any]:
        if not (isinstance(greenhouse_id, str) and GREENHOUSE_ID_RE.match(greenhouse_id)):
            raise PumpCommandError("greenhouse_id phải có dạng ghNN")
        if not (isinstance(zone_id, str) and ZONE_ID_RE.match(zone_id)):
            raise PumpCommandError("zone_id phải có dạng zN")
        if action not in ACTIONS:
            raise PumpCommandError("action phải là on hoặc off")
        if actor not in ACTORS:
            raise PumpCommandError(f"actor phải là một trong {', '.join(ACTORS)}")
        if action == "on":
            if isinstance(duration_s, bool) or not isinstance(duration_s, int) or not 1 <= duration_s <= MAX_DURATION_S:
                raise PumpCommandError(f"duration_s phải là số nguyên trong [1, {MAX_DURATION_S}]")
        else:
            duration_s = None

        now = self._clock()
        command_id = self._new_id()
        command = {
            "command_id": command_id,
            "greenhouse_id": greenhouse_id,
            "zone_id": zone_id,
            "action": action,
            "issued_at": iso_utc(now),
            "expires_at": iso_utc(now + timedelta(seconds=self.expires_s)),
            "actor": actor,
            "correlation_id": correlation_id or command_id,
        }
        if duration_s is not None:
            command["duration_s"] = duration_s

        # Ghi pending trước khi produce: kết quả có thể về trước khi hàm này trả về.
        key = command_key(command_id)
        self.redis.hset(key, mapping={
            "command_id": command_id, "greenhouse_id": greenhouse_id, "zone_id": zone_id, "action": action,
            "duration_s": "" if duration_s is None else str(duration_s), "issued_at": command["issued_at"],
            "expires_at": command["expires_at"], "status": "pending", "actor": actor,
            "updated_at": command["issued_at"], "rejection_reason": "",
        })
        self.redis.expire(key, COMMAND_TTL_S)
        error = self._produce(f"{greenhouse_id}-{zone_id}", command)
        if error is not None:
            self.redis.delete(key)  # lệnh không vào hàng đợi: không để lại bản pending giả
            raise DependencyUnavailable(f"Kafka không nhận lệnh bơm: {error}")
        logger.info("Lệnh %s %s %s/%s (%s s) đã vào %s", command_id, action, greenhouse_id, zone_id,
                    duration_s, self.topic)
        return {"command_id": command_id, "status": "pending", "issued_at": command["issued_at"],
                "expires_at": command["expires_at"]}

    def _produce(self, key: str, command: Dict[str, Any]) -> Optional[str]:
        outcome: Dict[str, Any] = {}

        def on_delivery(err, _msg):
            outcome["error"] = err

        try:
            self.producer.produce(self.topic, key=key.encode(), value=json.dumps(command).encode(),
                                  on_delivery=on_delivery)
        except Exception as exc:  # noqa: BLE001 - BufferError, KafkaException: lệnh không vào hàng đợi
            return repr(exc)
        self.producer.flush(self.delivery_timeout_s + 1.0)
        if "error" not in outcome:
            return "hết thời gian chờ Kafka xác nhận"
        return None if outcome["error"] is None else str(outcome["error"])

    def get(self, command_id: str) -> Optional[Dict[str, Any]]:
        raw = self.redis.hgetall(command_key(command_id)) or {}
        if not raw:
            return None
        fields = {_text(k): _text(v) for k, v in raw.items()}
        return {
            "command_id": fields.get("command_id", command_id),
            "greenhouse_id": fields.get("greenhouse_id"),
            "zone_id": fields.get("zone_id"),
            "action": fields.get("action"),
            "duration_s": int(fields["duration_s"]) if fields.get("duration_s") else None,
            "status": fields.get("status"),
            "reason": fields.get("rejection_reason") or None,
            "actor": fields.get("actor"),
            "issued_at": fields.get("issued_at"),
            "expires_at": fields.get("expires_at"),
            "updated_at": fields.get("updated_at"),
        }
