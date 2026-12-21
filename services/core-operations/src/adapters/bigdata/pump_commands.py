"""Gửi lệnh bơm `pump_command.v1` qua Kafka và giữ vòng đời lệnh ở Redis `cmd:{command_id}`.

Luồng (ADR-0002): `send` ghi `cmd:{id}` = pending (TTL 1 ngày) rồi produce `iot.actuator.commands`
(key `{gh}-{zone}`) và chờ Kafka xác nhận. Bridge chuyển lệnh xuống MQTT; kết quả
`pump_command_result.v1` về qua `iot.actuator.results` và `ActuatorFeedback` cập nhật `cmd:{id}`.
Trả về thành công chỉ có nghĩa là lệnh đã vào hàng đợi, không phải bơm đã chạy.

Quyền điều khiển (ADR-0003): mỗi zone có một chủ tại một thời điểm, lưu ở `gh:{gh}:z:{zone}:pump:control`
(tự hết hạn). Ưu tiên `user` > `schedule` > `auto`; lệnh của actor ưu tiên thấp hơn chủ hiện tại bị từ chối.
Kiểm tra quyền, nhận quyền và tạo `cmd:{id}` nằm trong một Lua script; Kafka lỗi thì hoàn tác cả hai.

Idempotency: với `idempotency_key`, `command_id` = uuid5(zone, key), nên gửi lại cùng key trong 1 ngày nhận lại
đúng lệnh cũ (không tạo lệnh mới); cùng key mà nội dung khác thì `PumpCommandConflict`.

Producer đặt `message.timeout.ms` bằng thời gian chờ: lệnh Kafka không nhận kịp sẽ bị librdkafka hủy,
không bị gửi muộn sau khi API đã báo lỗi.
"""
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

from src.adapters.bigdata.pump_audit import PumpAuditStore
from src.core.ports import DependencyUnavailable

logger = logging.getLogger(__name__)

COMMAND_TTL_S = 86400  # redis_keys.json: cmd:{command_id} ttl_seconds
MAX_DURATION_S = 3600  # pump_command.v1
ACTIONS = ("on", "off")
PRIORITY = {"auto": 1, "schedule": 2, "user": 3}  # ADR-0003
ACTORS = tuple(PRIORITY)
GREENHOUSE_ID_RE = re.compile(r"^gh[0-9]{2}$")
ZONE_ID_RE = re.compile(r"^z[0-9]+$")
IDEMPOTENCY_KEY_RE = re.compile(r"^[\x21-\x7e]{1,128}$")  # ASCII in được, không khoảng trắng
IDEMPOTENCY_NAMESPACE = uuid.UUID("5b0c3f6e-2d3c-4b8e-9a51-6f1d2c7e8a90")

# KEYS[1] = quyền điều khiển zone, KEYS[2] = cmd:{id}. ARGV: actor, priority, command_id, action, until (ISO),
# until_ms, release ("1": lệnh trả quyền), rồi các cặp field/value của cmd. Trả {"exists"} | {"held", actor,
# until, command_id} | {"ok", <các cặp field/value của quyền cũ, để hoàn tác>}.
ACQUIRE = """
if redis.call('EXISTS', KEYS[2]) == 1 then return {'exists'} end
local holder = redis.call('HGET', KEYS[1], 'actor')
if holder and holder ~= ARGV[1] and tonumber(ARGV[2]) < tonumber(redis.call('HGET', KEYS[1], 'priority') or '0') then
  return {'held', holder, redis.call('HGET', KEYS[1], 'until') or '', redis.call('HGET', KEYS[1], 'command_id') or ''}
end
local previous = redis.call('HGETALL', KEYS[1])
redis.call('HSET', KEYS[2], unpack(ARGV, 8))
redis.call('EXPIRE', KEYS[2], 86400)
redis.call('DEL', KEYS[1])
if ARGV[7] ~= '1' then
  redis.call('HSET', KEYS[1], 'actor', ARGV[1], 'priority', ARGV[2], 'command_id', ARGV[3], 'action', ARGV[4],
             'until', ARGV[5], 'until_ms', ARGV[6])
  redis.call('PEXPIREAT', KEYS[1], ARGV[6])
end
local reply = {'ok'}
for _, v in ipairs(previous) do table.insert(reply, v) end
return reply
"""

# Hoàn tác khi Kafka không nhận lệnh: xóa cmd, trả lại quyền cũ nếu quyền hiện tại vẫn là của lệnh này
# (hoặc lệnh này đã trả quyền). ARGV[1] = command_id, ARGV[2..] = quyền cũ.
RESTORE = """
redis.call('DEL', KEYS[2])
local current = redis.call('HGET', KEYS[1], 'command_id')
if current and current ~= ARGV[1] then return 0 end
redis.call('DEL', KEYS[1])
if #ARGV > 1 then
  redis.call('HSET', KEYS[1], unpack(ARGV, 2))
  local until_ms = redis.call('HGET', KEYS[1], 'until_ms')
  if until_ms then redis.call('PEXPIREAT', KEYS[1], until_ms) end
end
return 1
"""


class PumpCommandError(ValueError):
    """Lệnh không hợp lệ (lỗi của bên gọi, API trả 400)."""


class PumpCommandConflict(Exception):
    """Lệnh hợp lệ nhưng không nhận được (API trả 409): zone đang do actor ưu tiên cao hơn giữ, hoặc
    Idempotency-Key đã dùng cho lệnh khác."""

    def __init__(self, message: str, holder: Optional[str] = None, until: Optional[str] = None,
                 command_id: Optional[str] = None):
        super().__init__(message)
        self.holder, self.until, self.command_id = holder, until, command_id

    def detail(self) -> Dict[str, Any]:
        return {"message": str(self), "holder": self.holder, "until": self.until, "command_id": self.command_id}


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def command_key(command_id: str) -> str:
    return f"cmd:{command_id}"


def control_key(greenhouse_id: str, zone_id: str) -> str:
    return f"gh:{greenhouse_id}:z:{zone_id}:pump:control"


DEFAULT_CORE_ZONES = "gh01/z1"  # như SIM_PRIMARY_ZONES mặc định của simulator


def parse_zones(value: Optional[str]) -> frozenset:
    """"gh01/z1, gh02/z3" → {"gh01/z1", "gh02/z3"}: cùng cú pháp với SIM_PRIMARY_ZONES của simulator."""
    return frozenset(part.strip() for part in (value or "").split(",") if part.strip())


def control_mode(greenhouse_id: str, zone_id: str, core_zones: frozenset) -> str:
    """`mode` của GET …/pump: "core" nếu thiết bị không tự tưới (bơm chỉ chạy theo lệnh), "local" nếu thiết bị tự
    tưới theo độ ẩm đất và vẫn nhận lệnh tay."""
    return "core" if f"{greenhouse_id}/{zone_id}" in core_zones else "local"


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
                 delivery_timeout_s: float = 5.0, manual_hold_s: int = 900,
                 clock: Callable[[], datetime] = utc_now, new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
                 audit_store: Optional[PumpAuditStore] = None):
        self.redis = redis
        self.producer = producer
        self.topic = topic
        self.expires_s = expires_s
        self.delivery_timeout_s = delivery_timeout_s
        self.manual_hold_s = manual_hold_s
        self._clock = clock
        self._new_id = new_id
        self._acquire = redis.register_script(ACQUIRE) if producer is not None else None
        self._restore = redis.register_script(RESTORE) if producer is not None else None
        self.audit = audit_store if audit_store is not None else (
            PumpAuditStore(redis) if producer is not None else None
        )

    @staticmethod
    def _default_audit_source(actor: str, audit_source: Optional[str]) -> str:
        if audit_source is not None:
            return audit_source
        if actor == "schedule":
            return "schedule"
        if actor == "auto":
            return "auto"
        return "unknown"

    def send(self, greenhouse_id: str, zone_id: str, action: str, duration_s: Optional[int] = None,
             actor: str = "user", correlation_id: Optional[str] = None,
             idempotency_key: Optional[str] = None,
             audit_source: Optional[str] = None,
             audit_user_id: Optional[str] = None) -> Dict[str, Any]:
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
        eff_source = self._default_audit_source(actor, audit_source)
        eff_user_id = audit_user_id if eff_source in ("web", "telegram") else None
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) or not IDEMPOTENCY_KEY_RE.match(idempotency_key):
                raise PumpCommandError("Idempotency-Key phải là 1–128 ký tự ASCII in được, không khoảng trắng")
            command_id = str(uuid.uuid5(IDEMPOTENCY_NAMESPACE, f"{greenhouse_id}/{zone_id}/{idempotency_key}"))
            existing = self.get(command_id)
            if existing is not None:
                return self._replay_audited(existing, greenhouse_id, zone_id, action, duration_s, actor,
                                            eff_source, eff_user_id)
        else:
            command_id = self._new_id()

        now = self._clock()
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

        # Quyền giữ tới khi lệnh chắc chắn hết tác dụng: ON = hạn nhận lệnh + thời gian tưới; OFF thủ công
        # giữ thêm manual_hold_s để lịch/auto không bật lại ngay; OFF của lịch/auto trả quyền.
        if action == "on":
            until = now + timedelta(seconds=self.expires_s + duration_s)
        elif actor == "user":
            until = now + timedelta(seconds=self.manual_hold_s)
        else:
            until = None
        release = until is None
        until = until or now
        fields = {
            "command_id": command_id, "greenhouse_id": greenhouse_id, "zone_id": zone_id, "action": action,
            "duration_s": "" if duration_s is None else str(duration_s), "issued_at": command["issued_at"],
            "expires_at": command["expires_at"], "status": "pending", "actor": actor,
            "updated_at": command["issued_at"], "rejection_reason": "",
        }
        args = [actor, str(PRIORITY[actor]), command_id, action, iso_utc(until), str(int(until.timestamp() * 1000)),
                "1" if release else "0"]
        for name, value in fields.items():
            args += [name, value]
        # Ghi pending trước khi produce: kết quả có thể về trước khi hàm này trả về.
        keys = [control_key(greenhouse_id, zone_id), command_key(command_id)]
        reply = [_text(v) for v in self._acquire(keys=keys, args=args)]
        if reply[0] == "exists":  # cùng Idempotency-Key gửi đồng thời
            return self._replay_audited(self.get(command_id), greenhouse_id, zone_id, action, duration_s, actor,
                                        eff_source, eff_user_id)
        if reply[0] == "held":
            message = (f"Zone {greenhouse_id}/{zone_id} đang do '{reply[1]}' điều khiển tới {reply[2]}; "
                       f"'{actor}' có ưu tiên thấp hơn")
            if self.audit is not None:
                # Yêu cầu bị từ chối KHÔNG được gán vào command_id của lệnh đang giữ quyền.
                self.audit.record_command(
                    audit_id=uuid.uuid4().hex,
                    command_id=None,
                    greenhouse_id=greenhouse_id,
                    zone_id=zone_id,
                    source=eff_source,
                    user_id=eff_user_id,
                    actor=actor,
                    action=action,
                    requested_duration_s=duration_s,
                    requested_at=now,
                    status="rejected",
                    reason="control_held",
                    reason_detail=message,
                    blocking_command_id=reply[3] or None,
                )
            raise PumpCommandConflict(message, holder=reply[1], until=reply[2], command_id=reply[3] or None)
        # Ghi nhật ký pending trước khi produce: phản hồi thiết bị có thể về trước khi send() trả về.
        if self.audit is not None:
            self.audit.record_command(
                audit_id=command_id,
                command_id=command_id,
                greenhouse_id=greenhouse_id,
                zone_id=zone_id,
                source=eff_source,
                user_id=eff_user_id,
                actor=actor,
                action=action,
                requested_duration_s=duration_s,
                requested_at=now,
                status="pending",
            )
        error = self._produce(f"{greenhouse_id}-{zone_id}", command)
        if error is not None:
            self._restore(keys=keys, args=[command_id] + reply[1:])  # không để lại lệnh pending hay quyền giả
            if self.audit is not None:
                self.audit.mark_command_failed(
                    command_id,
                    "kafka_error",
                    f"Kafka không nhận lệnh bơm: {error}",
                    self._clock(),
                    greenhouse_id=greenhouse_id,
                    zone_id=zone_id,
                )
            raise DependencyUnavailable(f"Kafka không nhận lệnh bơm: {error}")
        logger.info("Lệnh %s %s %s/%s (%s s) đã vào %s", command_id, action, greenhouse_id, zone_id,
                    duration_s, self.topic)
        return {"command_id": command_id, "status": "pending", "issued_at": command["issued_at"],
                "expires_at": command["expires_at"]}

    def _replay_audited(self, existing: Dict[str, Any], greenhouse_id: str, zone_id: str, action: str,
                        duration_s: Optional[int], actor: str, audit_source: str,
                        audit_user_id: Optional[str]) -> Dict[str, Any]:
        if existing["action"] != action or existing["duration_s"] != duration_s:
            msg = "Idempotency-Key đã dùng cho một lệnh khác ở zone này"
            if self.audit is not None:
                self.audit.record_command(
                    audit_id=uuid.uuid4().hex,
                    command_id=None,
                    greenhouse_id=greenhouse_id,
                    zone_id=zone_id,
                    source=audit_source,
                    user_id=audit_user_id,
                    actor=actor,
                    action=action,
                    requested_duration_s=duration_s,
                    requested_at=self._clock(),
                    status="rejected",
                    reason="idempotency_conflict",
                    reason_detail=msg,
                    blocking_command_id=existing["command_id"],
                )
            raise PumpCommandConflict(msg, command_id=existing["command_id"])
        return {"command_id": existing["command_id"], "status": existing["status"], "issued_at": existing["issued_at"],
                "expires_at": existing["expires_at"], "replayed": True}

    @staticmethod
    def _replay(existing: Dict[str, Any], action: str, duration_s: Optional[int]) -> Dict[str, Any]:
        if existing["action"] != action or existing["duration_s"] != duration_s:
            raise PumpCommandConflict("Idempotency-Key đã dùng cho một lệnh khác ở zone này",
                                      command_id=existing["command_id"])
        return {"command_id": existing["command_id"], "status": existing["status"], "issued_at": existing["issued_at"],
                "expires_at": existing["expires_at"], "replayed": True}

    def control(self, greenhouse_id: str, zone_id: str) -> Optional[Dict[str, Any]]:
        """Chủ hiện tại của zone, hoặc None nếu không ai giữ quyền."""
        raw = self.redis.hgetall(control_key(greenhouse_id, zone_id)) or {}
        if not raw:
            return None
        fields = {_text(k): _text(v) for k, v in raw.items()}
        return {"actor": fields.get("actor"), "command_id": fields.get("command_id"), "action": fields.get("action"),
                "until": fields.get("until")}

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
