"""Đọc kết quả lệnh và trạng thái bơm từ Kafka, cập nhật Redis theo redis_keys.json (ADR-0002).

- `iot.actuator.results` (`pump_command_result.v1`) → `cmd:{command_id}`. Chỉ cập nhật lệnh đang
  `pending`, hoặc đang `failed/no_result` (kết quả thật tới muộn thắng phỏng đoán của core). Lệnh không
  do core tạo (không có `cmd:{id}`) bị bỏ qua.
- `iot.actuator.state` (`pump_state.v1`) → `gh:{gh}:z:{zone}:actuator:pump:state`. Chỉ ghi bản mới hơn
  theo `(event_time, seq)`, nên bản retained mà broker gửi lại khi bridge subscribe lại không làm lùi.
- `sweep()`: lệnh `pending` quá `expires_at` + grace mà chưa có kết quả → `failed`, `no_result`.
- Lệnh không được áp dụng (`rejected`, `expired`, `failed`, `no_result`) trả quyền điều khiển zone nếu quyền
  vẫn đang thuộc lệnh đó (ADR-0003), để lệnh hỏng không chặn lịch/auto tới hết hạn.

Mọi cập nhật là Lua nguyên tử và xử lý lại cùng record cho cùng kết quả, nên commit offset sau khi ghi
Redis (at-least-once) là an toàn.
"""
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from .pump_audit import PumpAuditStore
from .pump_commands import command_key, control_key, iso_utc, utc_now

logger = logging.getLogger(__name__)

ACTUATOR_TOPIC_RE = re.compile(r"^greenhouse/(gh[0-9]{2})/(z[0-9]+)/actuator/pump/(state|result)$")
RESULTS = ("applied", "rejected", "expired", "failed")
STATES = ("on", "off")

APPLY_RESULT = """
local status = redis.call('HGET', KEYS[1], 'status')
if not status then return -1 end
if status ~= 'pending' and not (status == 'failed' and redis.call('HGET', KEYS[1], 'rejection_reason') == 'no_result') then
  return 0
end
redis.call('HSET', KEYS[1], 'status', ARGV[1], 'rejection_reason', ARGV[2], 'updated_at', ARGV[3])
return 1
"""

# ARGV[1] = event_time chuẩn hóa (cố định độ rộng: so sánh chuỗi = so sánh thời gian), ARGV[2] = seq.
APPLY_STATE = """
local current = redis.call('HGET', KEYS[1], 'event_time')
if current then
  if ARGV[1] < current then return 0 end
  if ARGV[1] == current then
    local current_seq = tonumber(redis.call('HGET', KEYS[1], 'seq'))
    if current_seq and tonumber(ARGV[2]) <= current_seq then return 0 end
  end
end
redis.call('HSET', KEYS[1], unpack(ARGV, 3))
return 1
"""

RELEASE_IF_OWNER = """
if redis.call('HGET', KEYS[1], 'command_id') == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""

EXPIRE_PENDING = """
if redis.call('HGET', KEYS[1], 'status') ~= 'pending' then return 0 end
redis.call('HSET', KEYS[1], 'status', 'failed', 'rejection_reason', 'no_result', 'updated_at', ARGV[1])
return 1
"""


def pump_state_key(greenhouse_id: str, zone_id: str) -> str:
    return f"gh:{greenhouse_id}:z:{zone_id}:actuator:pump:state"


def _parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _text(value: Any) -> Any:
    return value.decode("utf-8") if isinstance(value, bytes) else value


class ActuatorFeedback:
    def __init__(self, redis, clock: Callable[[], datetime] = utc_now, no_result_grace_s: float = 10.0,
                 audit_store: Optional[PumpAuditStore] = None):
        self.redis = redis
        self._clock = clock
        self.no_result_grace_s = no_result_grace_s
        self._apply_result = redis.register_script(APPLY_RESULT)
        self._apply_state = redis.register_script(APPLY_STATE)
        self._expire_pending = redis.register_script(EXPIRE_PENDING)
        self._release_if_owner = redis.register_script(RELEASE_IF_OWNER)
        self.audit = audit_store if audit_store is not None else PumpAuditStore(redis)

    def handle(self, value: Optional[bytes]) -> str:
        """Xử lý một Kafka record (raw_envelope.v1). Trả nhãn kết quả để log/test."""
        try:
            envelope = json.loads(value)
        except (TypeError, ValueError, UnicodeDecodeError):
            return "invalid_envelope"
        if not isinstance(envelope, dict) or envelope.get("parse_error") or envelope.get("payload_encoding") != "text":
            return "invalid_payload"
        match = ACTUATOR_TOPIC_RE.match(str(envelope.get("mqtt_topic") or ""))
        if not match:
            return "unknown_topic"
        try:
            payload = json.loads(envelope["payload"])
        except (TypeError, ValueError):
            return "invalid_payload"
        if not isinstance(payload, dict):
            return "invalid_payload"
        greenhouse_id, zone_id, kind = match.groups()
        if kind == "result":
            return self._result(payload, greenhouse_id=greenhouse_id, zone_id=zone_id)
        return self._state(greenhouse_id, zone_id, payload, mqtt_retain=envelope.get("mqtt_retain"))

    def _result(self, payload: dict, greenhouse_id: str = "", zone_id: str = "") -> str:
        command_id, result, reason = payload.get("command_id"), payload.get("result"), payload.get("reason")
        if not isinstance(command_id, str) or not command_id or result not in RESULTS:
            return "invalid_result"
        if reason is not None and not isinstance(reason, str):
            return "invalid_result"
        now = self._clock()
        outcome = int(self._apply_result(keys=[command_key(command_id)],
                                         args=[result, reason or "", iso_utc(now)]))
        if outcome == 1 and result != "applied":
            self._release(command_id)
        if self.audit is not None and outcome in (1, -1):
            # Ghi cả khi cmd:{id} chưa kịp xuất hiện (phản hồi đến trước send()).
            self.audit.record_result(
                command_id,
                result,
                reason or "",
                now,
                result_event_time=_parse_time(payload.get("event_time")),
                greenhouse_id=greenhouse_id,
                zone_id=zone_id,
                only_if_pending=False,
            )
        return {1: f"result_{result}", 0: "result_already_final", -1: "result_unknown_command"}[outcome]

    def _release(self, command_id: str) -> None:
        greenhouse_id, zone_id = (_text(v) for v in self.redis.hmget(command_key(command_id), "greenhouse_id", "zone_id"))
        if greenhouse_id and zone_id:
            self._release_if_owner(keys=[control_key(greenhouse_id, zone_id)], args=[command_id])

    def _state(self, greenhouse_id: str, zone_id: str, payload: dict,
               mqtt_retain: Optional[bool] = None) -> str:
        state, seq, boot_id = payload.get("state"), payload.get("seq"), payload.get("boot_id")
        event_time = _parse_time(payload.get("event_time"))
        command_id = payload.get("command_id")
        if (state not in STATES or event_time is None or isinstance(seq, bool) or not isinstance(seq, int)
                or seq < 0 or not isinstance(boot_id, str) or not (command_id is None or isinstance(command_id, str))):
            return "invalid_state"
        stamp = iso_utc(event_time)
        args = [stamp, str(seq), "state", state, "command_id", command_id or "", "event_time", stamp,
                "boot_id", boot_id, "seq", str(seq)]
        written = int(self._apply_state(keys=[pump_state_key(greenhouse_id, zone_id)], args=args))
        if self.audit is not None:
            # Audit tự theo dõi boot_id nên vẫn ghi nhận đúng khi thiết bị reboot (seq reset về 0).
            self.audit.record_pump_state(
                greenhouse_id,
                zone_id,
                state,
                event_time,
                boot_id,
                seq,
                command_id,
                self._clock(),
                mqtt_retain=mqtt_retain,
            )
        return "state_updated" if written else "state_stale"

    def sweep(self) -> int:
        """Đánh dấu `failed/no_result` cho lệnh pending đã quá hạn. Trả số lệnh bị đánh dấu."""
        now = self._clock()
        deadline = now - timedelta(seconds=self.no_result_grace_s)
        marked = 0
        for key in self.redis.scan_iter(match="cmd:*", count=200):
            status, expires_at = (_text(v) for v in self.redis.hmget(key, "status", "expires_at"))
            expires = _parse_time(expires_at)
            if status == "pending" and expires is not None and expires < deadline:
                if int(self._expire_pending(keys=[_text(key)], args=[iso_utc(now)])):
                    cmd_id = _text(key)[len("cmd:"):]
                    marked += 1
                    self._release(cmd_id)
                    if self.audit is not None:
                        self.audit.record_result(cmd_id, "failed", "no_result", now, only_if_pending=True)
        if marked:
            logger.warning("%d lệnh bơm quá hạn không có kết quả: failed/no_result", marked)
        return marked


class FeedbackRunner(threading.Thread):
    """Luồng nền: poll Kafka, ghi Redis, commit sau khi ghi; quét lệnh quá hạn mỗi `sweep_interval_s`."""

    def __init__(self, feedback: ActuatorFeedback, consumer_factory: Callable[[], Any], topics,
                 sweep_interval_s: float = 5.0):
        super().__init__(name="actuator-feedback", daemon=True)
        self.feedback = feedback
        self.consumer_factory = consumer_factory
        self.topics = list(topics)
        self.sweep_interval_s = sweep_interval_s
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        consumer = self.consumer_factory()
        consumer.subscribe(self.topics)
        logger.info("Actuator feedback: đọc %s", ", ".join(self.topics))
        last_sweep = 0.0
        try:
            while not self._stop_event.is_set():
                message = consumer.poll(1.0)
                if message is not None and not message.error():
                    self._process(consumer, message)
                elif message is not None:
                    logger.warning("Actuator feedback Kafka: %s", message.error())
                if time.monotonic() - last_sweep >= self.sweep_interval_s:
                    last_sweep = time.monotonic()
                    try:
                        self.feedback.sweep()
                    except Exception:  # noqa: BLE001 - Redis tạm lỗi không được làm chết luồng
                        logger.exception("Quét lệnh quá hạn lỗi")
        finally:
            consumer.close()

    def _process(self, consumer, message) -> None:
        # Redis lỗi thì thử lại cùng record (không bỏ qua, không commit) cho tới khi được hoặc bị dừng.
        while not self._stop_event.is_set():
            try:
                outcome = self.feedback.handle(message.value())
                break
            except Exception:  # noqa: BLE001
                logger.exception("Ghi Redis cho %s[%d]@%d lỗi; thử lại", message.topic(), message.partition(),
                                 message.offset())
                self._stop_event.wait(2.0)
        else:
            return
        if not outcome.startswith(("state_", "result_")):
            logger.warning("Bỏ record %s[%d]@%d: %s", message.topic(), message.partition(), message.offset(), outcome)
        consumer.commit(message=message, asynchronous=True)
