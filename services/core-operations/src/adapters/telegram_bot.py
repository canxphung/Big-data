"""Bot Telegram hai chiều: long polling, Redis lease, tra cứu, phân quyền và điều khiển bơm có xác nhận.

Giao diện nội bộ dùng chung:
- `TelegramBotRunner(client=..., redis=..., factory=..., settings=...)`
  với `start()`, `stop()`, `join(timeout=...)`.
- `alert_keyboard(gh, zone) -> dict | None` (zone có thể là None).
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple

from redis import RedisError

from src.adapters.bigdata.pump_commands import (GREENHOUSE_ID_RE, ZONE_ID_RE, PumpCommandConflict,
                                                PumpCommandError)
from src.adapters.telegram_access import AccessDecision, TelegramAccessChecker, normalize_chat_id
from src.adapters.telegram_queries import (DEPENDENCY_ERRORS, QueryResult, check_zone_pump_on_safety,
                                           format_command_result, query_alerts, query_pipeline,
                                           query_report, query_status, query_zone)

logger = logging.getLogger(__name__)

LEASE_KEY = "telegram:bot:lease"
OFFSET_KEY = "telegram:bot:offset"
SEEN_UPDATE_PREFIX = "telegram:bot:seen_update:"
CONFIRM_PREFIX = "telegram:bot:confirm:"
LINK_RATE_PREFIX = "telegram:bot:link_rate:"
LINK_RATE_MAX_ATTEMPTS = 10
LINK_RATE_WINDOW_S = 300
# Chat riêng chưa liên kết bấm Start (`/start` không mã) hoặc gửi /help: trả hướng dẫn liên kết, mỗi chat tối đa
# một lần trong khoảng này để không bị spam. Nhóm chưa liên kết vẫn im lặng.
LINK_GUIDE_PREFIX = "telegram:bot:link_guide:"
LINK_GUIDE_COOLDOWN_S = 60

ALLOWED_ON_DURATIONS: Tuple[int, ...] = (60, 300)
TERMINAL_COMMAND_STATUSES = frozenset({"applied", "rejected", "expired", "failed"})
COMMAND_RE = re.compile(r"^/([A-Za-z0-9_]+)(?:@([A-Za-z0-9_]+))?$")
NONCE_RE = re.compile(r"^[0-9a-f]{16,40}$")
MAX_CALLBACK_ANSWER_LEN = 200

RENEW_LEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('PEXPIRE', KEYS[1], ARGV[2])
  return 1
end
return 0
"""

RELEASE_LEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

UPDATE_OFFSET_LUA = """
local cur = redis.call('GET', KEYS[1])
if (not cur) or (tonumber(ARGV[1]) > tonumber(cur)) then
  redis.call('SET', KEYS[1], ARGV[1])
  return 1
end
return 0
"""

# KEYS[1] = confirm key
# ARGV: 1=tg_user_id, 2=chat_id, 3=app_user_id, 4=gh, 5=zone, 6=action, 7=duration_str, 8=now_ts, 9=used_ttl_s
CONSUME_CONFIRM_LUA = """
if redis.call('EXISTS', KEYS[1]) == 0 then return {'missing'} end
if redis.call('HGET', KEYS[1], 'telegram_user_id') ~= ARGV[1] then return {'mismatch'} end
if redis.call('HGET', KEYS[1], 'chat_id') ~= ARGV[2] then return {'mismatch'} end
if redis.call('HGET', KEYS[1], 'status') ~= 'pending' then return {'already_used'} end
local expires_at = tonumber(redis.call('HGET', KEYS[1], 'expires_at') or '0')
if tonumber(ARGV[8]) > expires_at then
  redis.call('DEL', KEYS[1])
  return {'expired'}
end
if redis.call('HGET', KEYS[1], 'app_user_id') ~= ARGV[3]
  or redis.call('HGET', KEYS[1], 'greenhouse_id') ~= ARGV[4]
  or redis.call('HGET', KEYS[1], 'zone_id') ~= ARGV[5]
  or redis.call('HGET', KEYS[1], 'action') ~= ARGV[6]
  or (redis.call('HGET', KEYS[1], 'duration_s') or '') ~= ARGV[7] then
  return {'mismatch'}
end
redis.call('HSET', KEYS[1], 'status', 'used')
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[9]))
return {'ok', redis.call('HGET', KEYS[1], 'idempotency_key') or ''}
"""

CANCEL_CONFIRM_LUA = """
if redis.call('EXISTS', KEYS[1]) == 0 then return {'missing'} end
if redis.call('HGET', KEYS[1], 'telegram_user_id') ~= ARGV[1] then return {'mismatch'} end
if redis.call('HGET', KEYS[1], 'chat_id') ~= ARGV[2] then return {'mismatch'} end
if redis.call('HGET', KEYS[1], 'status') ~= 'pending' then return {'already_used'} end
redis.call('DEL', KEYS[1])
return {'ok'}
"""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return "" if value is None else str(value)


def _decode_hash(raw: Any) -> Dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    return {_text(k): _text(v) for k, v in raw.items()}


def _valid_gh(gh: Any) -> bool:
    return isinstance(gh, str) and bool(GREENHOUSE_ID_RE.match(gh))


def _valid_zone(zone: Any) -> bool:
    return isinstance(zone, str) and bool(ZONE_ID_RE.match(zone))


def alert_keyboard(gh: str, zone: Optional[str]) -> Optional[Dict[str, Any]]:
    """Tạo bàn phím inline cho tin cảnh báo Telegram.

    - Cảnh báo toàn nhà kính (`zone is None`): chỉ có nút xem/cảnh báo, KHÔNG có nút bơm.
    - Cảnh báo zone: không gắn sẵn nút BẬT bơm (tránh gợi ý bật khi rò rỉ, bơm không nước,
      hoặc tín hiệu không đáng tin cậy). Người vận hành bấm "Xem chi tiết" để bot kiểm tra
      trạng thái hiện tại trước khi hiển thị lựa chọn bật bơm.
    """
    if not _valid_gh(gh):
        return None
    if zone is None:
        return {
            "inline_keyboard": [
                [
                    {"text": "📊 Xem nhà kính", "callback_data": f"cmd:status:{gh}"},
                    {"text": "⚠️ Cảnh báo", "callback_data": f"cmd:alerts:{gh}"},
                ]
            ]
        }
    if not _valid_zone(zone):
        return None
    return {
        "inline_keyboard": [
            [
                {"text": "🔍 Xem chi tiết", "callback_data": f"cmd:zone:{gh}:{zone}"},
                {"text": "🛑 Tắt bơm", "callback_data": f"pmp:ask:{gh}:{zone}:off:0"},
            ],
            [
                {"text": "⚠️ Cảnh báo", "callback_data": f"cmd:alerts:{gh}"},
            ],
        ]
    }


def parse_bot_command(text: str, bot_username: str = "") -> Optional[Tuple[str, List[str]]]:
    """Tách lệnh `/cmd[@botname] arg1 arg2`. Bỏ qua lệnh gửi cho bot khác trong nhóm."""
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    parts = stripped.split()
    match = COMMAND_RE.match(parts[0])
    if not match:
        return None
    command = f"/{match.group(1).lower()}"
    mention = (match.group(2) or "").lower()
    expected_bot = (bot_username or "").strip().lstrip("@").lower()
    if mention and expected_bot and mention != expected_bot:
        return None
    return command, parts[1:]


def _help_text() -> str:
    return (
        "Các lệnh SmartWater:\n"
        "• /status [gh01] — trạng thái nhà kính, mực nước và bơm\n"
        "• /zone gh01 z1 — chi tiết cảm biến và điều khiển bơm zone\n"
        "• /alerts [gh01] — cảnh báo đang mở (7 ngày gần nhất)\n"
        "• /pipeline — chỉ số xử lý Spark streaming\n"
        "• /report [gh01] — thống kê ngày theo múi giờ nhà kính\n"
        "• /link <MÃ> — liên kết tài khoản hoặc nhóm bằng mã trên trang Hồ sơ (/profile)\n"
        "• /unlink — hủy liên kết chat hiện tại"
    )


def _link_guide_text() -> str:
    return (
        "👋 Chào bạn! Đây là bot cảnh báo nhà kính SmartWater.\n\n"
        "Chat này chưa liên kết với tài khoản SmartWater nào. Cách liên kết:\n"
        "1. Đăng nhập web SmartWater, vào trang Hồ sơ (/profile).\n"
        "2. Bấm \"Tạo mã liên kết\".\n"
        "3. Quét mã QR bằng điện thoại, hoặc gửi cho bot: /link <MÃ>\n\n"
        "Sau khi liên kết, gõ /help để xem các lệnh."
    )


def _format_chat_title(chat: Mapping[str, Any], from_user: Mapping[str, Any]) -> str:
    title = chat.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()[:160]
    parts = []
    for key in ("first_name", "last_name"):
        val = from_user.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    if parts:
        return " ".join(parts)[:160]
    username = from_user.get("username")
    if isinstance(username, str) and username.strip():
        return f"@{username.strip().lstrip('@')}"[:160]
    return ""


class TelegramBotRunner(threading.Thread):
    """Luồng nền long polling cập nhật Telegram với Redis lease và xác nhận điều khiển bơm."""

    def __init__(
        self,
        client,
        redis,
        factory,
        settings: Callable[[], Mapping[str, Any]],
        *,
        access_checker: Optional[TelegramAccessChecker] = None,
        bot_username: Optional[str] = None,
        poll_timeout_s: int = 20,
        lease_ttl_s: float = 45.0,
        lease_renew_interval_s: Optional[float] = None,
        lease_retry_s: float = 1.0,
        disabled_poll_s: float = 1.0,
        confirm_ttl_s: int = 60,
        consumed_confirm_ttl_s: int = 120,
        seen_update_ttl_s: int = 3600,
        max_update_age_s: float = 120.0,
        feedback_poll_interval_s: float = 1.0,
        feedback_wait_s: float = 75.0,
        max_watchers: int = 16,
        max_backoff_s: float = 30.0,
        worker_id: Optional[str] = None,
        clock: Callable[[], datetime] = _utc_now,
    ):
        super().__init__(name="telegram-bot", daemon=True)
        self.client = client
        self.redis = redis
        self.factory = factory
        self._settings = settings
        self.access = access_checker if access_checker is not None else TelegramAccessChecker.from_env()
        self.bot_username = (os.getenv("TELEGRAM_BOT_USERNAME", "") if bot_username is None else bot_username).strip()
        self.poll_timeout_s = int(poll_timeout_s)
        self.lease_ttl_s = float(lease_ttl_s)
        self.lease_renew_interval_s = (
            float(lease_renew_interval_s)
            if lease_renew_interval_s is not None
            else max(0.05, self.lease_ttl_s / 3.0)
        )
        self.lease_retry_s = float(lease_retry_s)
        self.disabled_poll_s = float(disabled_poll_s)
        self.confirm_ttl_s = int(confirm_ttl_s)
        self.consumed_confirm_ttl_s = int(consumed_confirm_ttl_s)
        self.seen_update_ttl_s = int(seen_update_ttl_s)
        self.max_update_age_s = float(max_update_age_s)
        self.feedback_poll_interval_s = float(feedback_poll_interval_s)
        self.feedback_wait_s = float(feedback_wait_s)
        self.max_watchers = int(max_watchers)
        self.max_backoff_s = float(max_backoff_s)
        self.worker_id = worker_id or f"{os.getpid()}-{uuid.uuid4().hex}"
        self._clock = clock

        self._stop_event = threading.Event()
        self._lease_lost = threading.Event()
        self._has_lease = False
        self._renew_stop: Optional[threading.Event] = None
        self._renew_thread: Optional[threading.Thread] = None
        self._watchers_lock = threading.Lock()
        self._watchers: Set[threading.Thread] = set()
        self._offset: Optional[int] = None

        self._renew_lease_script = self.redis.register_script(RENEW_LEASE_LUA)
        self._release_lease_script = self.redis.register_script(RELEASE_LEASE_LUA)
        self._update_offset_script = self.redis.register_script(UPDATE_OFFSET_LUA)
        self._consume_confirm_script = self.redis.register_script(CONSUME_CONFIRM_LUA)
        self._cancel_confirm_script = self.redis.register_script(CANCEL_CONFIRM_LUA)

    def stop(self) -> None:
        self._stop_event.set()
        self._stop_renewer()

    def join(self, timeout: Optional[float] = None) -> None:
        deadline = None if timeout is None else (time.monotonic() + timeout)
        if self.ident is not None:
            super().join(timeout=timeout)
        with self._watchers_lock:
            watchers = list(self._watchers)
        for watcher in watchers:
            if deadline is None:
                watcher.join()
            else:
                remaining = max(0.0, deadline - time.monotonic())
                watcher.join(timeout=remaining)

    def _now(self) -> datetime:
        return self._clock()

    def _now_ts(self) -> float:
        return self._now().timestamp()

    def _supports_self_link(self) -> bool:
        return bool(getattr(self.access, "supports_self_link", False))

    def _snapshot(self) -> Tuple[bool, str]:
        try:
            snap = self._settings() or {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không đọc được settings Telegram (%s)", type(exc).__name__)
            return False, ""
        enabled = snap.get("enabled") is True
        chat_id = str(snap.get("chat_id") or "").strip()
        return enabled and (bool(chat_id) or self._supports_self_link()), chat_id

    def _should_send_link_guide(self, chat: Any, from_user: Any, message: Mapping[str, Any]) -> bool:
        """Chỉ chat riêng của người thật, chưa nhận hướng dẫn trong LINK_GUIDE_COOLDOWN_S giây gần nhất."""
        if not isinstance(chat, Mapping) or chat.get("type") != "private":
            return False
        if message.get("sender_chat") is not None:
            return False
        if not isinstance(from_user, Mapping) or from_user.get("is_bot") is True:
            return False
        chat_id = normalize_chat_id(chat.get("id"))
        if not chat_id:
            return False
        try:
            return bool(self.redis.set(f"{LINK_GUIDE_PREFIX}{chat_id}", "1", nx=True, ex=LINK_GUIDE_COOLDOWN_S))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không ghi được nhịp gửi hướng dẫn liên kết (%s)", type(exc).__name__)
            return False

    def _check_link_rate_limit(self, tg_user_id: str) -> bool:
        """Trả True nếu được phép thử `/link`, False nếu vượt ngưỡng tạm thời."""
        key = f"{LINK_RATE_PREFIX}{tg_user_id}"
        try:
            if hasattr(self.redis, "incr"):
                count = int(self.redis.incr(key))
                if count == 1 and hasattr(self.redis, "expire"):
                    self.redis.expire(key, LINK_RATE_WINDOW_S)
                return count <= LINK_RATE_MAX_ATTEMPTS
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không kiểm tra được giới hạn tần suất /link (%s)", type(exc).__name__)
        return True

    def _lease_ttl_ms(self) -> int:
        return max(100, int(self.lease_ttl_s * 1000))

    def _acquire_lease(self) -> bool:
        try:
            acquired = bool(self.redis.set(LEASE_KEY, self.worker_id, nx=True, px=self._lease_ttl_ms()))
        except RedisError as exc:
            logger.warning("Không lấy được Redis lease bot Telegram: %s", type(exc).__name__)
            return False
        if acquired:
            self._has_lease = True
            self._lease_lost.clear()
            self._offset = self._load_offset()
            self._start_renewer()
        return acquired

    def _renew_lease(self) -> bool:
        if not self._has_lease:
            return False
        try:
            ok = int(self._renew_lease_script(keys=[LEASE_KEY], args=[self.worker_id, str(self._lease_ttl_ms())])) == 1
        except Exception as exc:  # noqa: BLE001 - fail closed when lease cannot be verified
            logger.warning("Không gia hạn được Redis lease bot Telegram: %s", type(exc).__name__)
            ok = False
        if not ok:
            self._lease_lost.set()
            self._has_lease = False
        return ok

    def _release_lease(self) -> None:
        self._stop_renewer()
        if not self._has_lease:
            return
        try:
            self._release_lease_script(keys=[LEASE_KEY], args=[self.worker_id])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không giải phóng được Redis lease bot Telegram: %s", type(exc).__name__)
        finally:
            self._has_lease = False

    def _start_renewer(self) -> None:
        self._stop_renewer()
        stop_event = threading.Event()
        self._renew_stop = stop_event

        def _loop() -> None:
            while not stop_event.wait(self.lease_renew_interval_s) and not self._stop_event.is_set():
                if not self._renew_lease():
                    return

        thread = threading.Thread(target=_loop, name=f"telegram-lease-{self.worker_id[:8]}", daemon=True)
        self._renew_thread = thread
        thread.start()

    def _stop_renewer(self) -> None:
        stop_event, thread = self._renew_stop, self._renew_thread
        self._renew_stop = None
        self._renew_thread = None
        if stop_event is not None:
            stop_event.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def _load_offset(self) -> Optional[int]:
        try:
            raw = self.redis.get(OFFSET_KEY)
            if raw is None:
                return None
            return int(_text(raw))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không đọc được offset bot Telegram: %s", type(exc).__name__)
            return None

    def _commit_offset(self, next_offset: int) -> None:
        if self._offset is None or next_offset > self._offset:
            self._offset = next_offset
        try:
            self._update_offset_script(keys=[OFFSET_KEY], args=[str(next_offset)])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không ghi được offset bot Telegram: %s", type(exc).__name__)

    def _claim_update(self, update_id: int) -> bool:
        try:
            return bool(self.redis.set(f"{SEEN_UPDATE_PREFIX}{update_id}", "1", nx=True, ex=self.seen_update_ttl_s))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không kiểm tra được trùng lặp update_id: %s", type(exc).__name__)
            return False

    def _send(self, chat_id: str, text: str, reply_markup: Optional[Dict[str, Any]] = None) -> None:
        try:
            self.client.send_message(chat_id, text, reply_markup=reply_markup)
        except Exception as exc:  # noqa: BLE001 - client đã che token; tránh crash polling loop
            logger.warning("Gửi tin Telegram thất bại (%s)", type(exc).__name__)

    def _answer_callback(self, callback_query_id: Optional[str], text: str) -> None:
        if not callback_query_id:
            return
        safe_text = (text or "")[:MAX_CALLBACK_ANSWER_LEN]
        try:
            self.client.answer_callback_query(callback_query_id, safe_text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Phản hồi callback Telegram thất bại (%s)", type(exc).__name__)

    def _has_active_lease(self) -> bool:
        return self._has_lease and not self._lease_lost.is_set() and self._renew_lease()

    def run(self) -> None:
        backoff_s = 0.0
        try:
            while not self._stop_event.is_set():
                enabled, expected_chat_id = self._snapshot()
                if not enabled:
                    if self._has_lease:
                        self._release_lease()
                    self._stop_event.wait(self.disabled_poll_s)
                    continue

                if not self._has_lease or self._lease_lost.is_set():
                    if self._has_lease:
                        self._release_lease()
                    if not self._acquire_lease():
                        self._stop_event.wait(self.lease_retry_s)
                        continue
                    logger.info("Đã nhận lease bot Telegram (%s)", self.worker_id)

                if not self._has_active_lease():
                    self._release_lease()
                    self._stop_event.wait(self.lease_retry_s)
                    continue

                try:
                    updates = self.client.get_updates(self._offset, timeout_s=self.poll_timeout_s)
                    backoff_s = 0.0
                except Exception as exc:  # noqa: BLE001
                    retry_after = getattr(exc, "retry_after_s", None)
                    if isinstance(retry_after, (int, float)) and retry_after > 0:
                        wait_s = min(float(retry_after), self.max_backoff_s)
                    else:
                        backoff_s = 1.0 if backoff_s <= 0 else min(backoff_s * 2.0, self.max_backoff_s)
                        wait_s = backoff_s
                    logger.warning("Poll Telegram lỗi (%s), thử lại sau %.1fs", type(exc).__name__, wait_s)
                    self._stop_event.wait(wait_s)
                    continue

                for update in updates or []:
                    if self._stop_event.is_set():
                        break
                    enabled_now, chat_now = self._snapshot()
                    if not enabled_now:
                        self._release_lease()
                        break
                    if not self._has_active_lease():
                        self._release_lease()
                        break
                    self._process_update(update, expected_chat_id=chat_now)
        finally:
            self._release_lease()

    def _process_update(self, update: Any, expected_chat_id: str) -> None:
        if not isinstance(update, Mapping):
            return
        raw_update_id = update.get("update_id")
        if isinstance(raw_update_id, bool) or not isinstance(raw_update_id, int):
            return
        update_id = raw_update_id

        current_offset = self._load_offset()
        if current_offset is not None and (self._offset is None or current_offset > self._offset):
            self._offset = current_offset

        callback = update.get("callback_query")
        if self._offset is not None and update_id < self._offset:
            if isinstance(callback, Mapping):
                self._answer_callback(callback.get("id"), "Yêu cầu cũ hoặc đã được xử lý.")
            return

        if not self._claim_update(update_id):
            if isinstance(callback, Mapping):
                self._answer_callback(callback.get("id"), "Yêu cầu đã được xử lý.")
            self._commit_offset(update_id + 1)
            return

        try:
            if isinstance(callback, Mapping):
                self._handle_callback(callback, expected_chat_id)
            elif isinstance(update.get("message"), Mapping):
                self._handle_message(update["message"], expected_chat_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Xử lý cập nhật Telegram lỗi (%s)", type(exc).__name__)
        finally:
            if self._has_lease and not self._lease_lost.is_set():
                self._commit_offset(update_id + 1)

    def _handle_chat_migration(self, old_chat_id: str, new_chat_id: str) -> None:
        if not self._supports_self_link() or not callable(getattr(self.access, "migrate_chat", None)):
            return
        should_lookup = getattr(self.access, "should_lookup_chat", None)
        if callable(should_lookup) and not should_lookup(old_chat_id):
            return
        try:
            result = self.access.migrate_chat(old_chat_id, new_chat_id)
            migrated = int((result or {}).get("migrated") or 0) if isinstance(result, Mapping) else 0
            dedup = int((result or {}).get("deduplicated") or 0) if isinstance(result, Mapping) else 0
            if migrated or dedup:
                logger.info(
                    "Đã chuyển liên kết Telegram %s -> %s (migrated=%d, deduplicated=%d)",
                    old_chat_id, new_chat_id, migrated, dedup,
                )
        except Exception as exc:  # noqa: BLE001 - alert runner cũng sẽ thử lại khi gặp migrate_to_chat_id
            logger.warning(
                "Chuyển liên kết Telegram %s -> %s thất bại (%s)",
                old_chat_id, new_chat_id, type(exc).__name__,
            )

    def _handle_message(self, message: Mapping[str, Any], expected_chat_id: str) -> None:
        # Xử lý tin dịch vụ khi Telegram nâng nhóm thường lên supergroup (không có trường text).
        migrate_to = normalize_chat_id(message.get("migrate_to_chat_id"))
        if migrate_to:
            chat_obj = message.get("chat")
            old_chat = normalize_chat_id(chat_obj.get("id")) if isinstance(chat_obj, Mapping) else None
            if old_chat and old_chat != migrate_to:
                self._handle_chat_migration(old_chat, migrate_to)
            return
        migrate_from = normalize_chat_id(message.get("migrate_from_chat_id"))
        if migrate_from:
            chat_obj = message.get("chat")
            new_chat = normalize_chat_id(chat_obj.get("id")) if isinstance(chat_obj, Mapping) else None
            if new_chat and migrate_from != new_chat:
                self._handle_chat_migration(migrate_from, new_chat)
            return

        text = message.get("text")
        if not isinstance(text, str):
            return
        parsed = parse_bot_command(text, bot_username=self.bot_username)
        if parsed is None:
            return
        command, args = parsed

        # Từ chối tin lệnh quá cũ (ví dụ backlog trước khi bot khởi động lại).
        msg_date = message.get("date")
        if msg_date is not None:
            if isinstance(msg_date, bool) or not isinstance(msg_date, (int, float)):
                return
            age_s = self._now_ts() - float(msg_date)
            if age_s > self.max_update_age_s:
                logger.info("Bỏ qua lệnh Telegram quá cũ (%.0fs)", age_s)
                return

        chat = message.get("chat") or {}
        from_user = message.get("from")
        chat_id = chat.get("id") if isinstance(chat, Mapping) else None
        user_id = from_user.get("id") if isinstance(from_user, Mapping) else None
        reply_chat_id = normalize_chat_id(chat_id) or expected_chat_id

        # Tự liên kết bằng mã một lần: `/link <MÃ>` (cả DM lẫn nhóm) hoặc `/start <MÃ>` (deep link DM).
        if command == "/link" or (command == "/start" and len(args) == 1):
            self._handle_link_command(
                code=args[0] if args else "",
                chat=chat if isinstance(chat, Mapping) else {},
                from_user=from_user if isinstance(from_user, Mapping) else None,
                sender_chat=message.get("sender_chat"),
                reply_chat_id=reply_chat_id,
            )
            return

        if command == "/unlink":
            self._handle_unlink_command(
                chat=chat if isinstance(chat, Mapping) else {},
                from_user=from_user if isinstance(from_user, Mapping) else None,
                sender_chat=message.get("sender_chat"),
                reply_chat_id=reply_chat_id,
            )
            return

        decision = self.access.authorize(
            chat_id=chat_id,
            user_id=user_id,
            expected_chat_id=expected_chat_id,
            require_control=False,
            from_user=from_user if isinstance(from_user, Mapping) else None,
            sender_chat=message.get("sender_chat"),
        )
        if not decision.allowed:
            if decision.reason != "wrong_chat":
                self._send(reply_chat_id, f"⛔ {decision.message}")
            elif command in ("/start", "/help") and self._should_send_link_guide(chat, from_user, message):
                self._send(reply_chat_id, _link_guide_text())
            return

        result = self._dispatch_command(command, args, decision)
        if result is not None:
            self._send(reply_chat_id, result.text, reply_markup=result.reply_markup)

    def _handle_link_command(
        self,
        *,
        code: str,
        chat: Mapping[str, Any],
        from_user: Optional[Mapping[str, Any]],
        sender_chat: Optional[Any],
        reply_chat_id: str,
    ) -> None:
        from src.adapters.telegram_access import normalize_telegram_user_id

        actual_chat = normalize_chat_id(chat.get("id"))
        if not actual_chat:
            return
        if sender_chat is not None:
            self._send(actual_chat, "⛔ Không chấp nhận liên kết ẩn danh hoặc dưới danh nghĩa kênh/nhóm.")
            return
        if isinstance(from_user, Mapping) and from_user.get("is_bot") is True:
            return
        tg_user_id = normalize_telegram_user_id(from_user.get("id") if isinstance(from_user, Mapping) else None)
        if not tg_user_id:
            self._send(actual_chat, "⛔ Không xác định được ID người gửi Telegram hợp lệ.")
            return
        if not self._supports_self_link():
            self._send(actual_chat, "⛔ Tính năng tự liên kết Telegram chưa được cấu hình trên máy chủ.")
            return
        if not code.strip():
            self._send(
                actual_chat,
                "Cách liên kết:\n1. Mở trang Hồ sơ (/profile) trên SmartWater.\n"
                "2. Bấm \"Tạo mã liên kết Telegram\".\n"
                "3. Gửi lệnh /link <MÃ> tại đây (hiệu lực 10 phút, dùng một lần).",
            )
            return
        if not self._check_link_rate_limit(tg_user_id):
            self._send(actual_chat, "⛔ Bạn thử mã liên kết quá nhiều lần. Vui lòng chờ 5 phút rồi thử lại.")
            return

        raw_type = str(chat.get("type") or "private").lower()
        chat_type = raw_type if raw_type in ("private", "group", "supergroup", "channel") else "private"
        chat_title = _format_chat_title(chat, from_user or {})
        tg_username = str((from_user or {}).get("username") or "").strip().lstrip("@")
        try:
            outcome = self.access.consume_link_code(
                code=code.strip(),
                telegram_user_id=tg_user_id,
                chat_id=actual_chat,
                chat_type=chat_type,
                chat_title=chat_title,
                telegram_username=tg_username,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Lỗi xác thực mã liên kết Telegram (%s)", type(exc).__name__)
            self._send(actual_chat, "⛔ Không thể kết nối dịch vụ tài khoản lúc này. Vui lòng thử lại sau.")
            return

        if not isinstance(outcome, Mapping) or outcome.get("ok") is not True:
            err = (outcome or {}).get("error") if isinstance(outcome, Mapping) else "error"
            if err == "telegram_user_already_linked":
                self._send(
                    actual_chat,
                    "⛔ Tài khoản Telegram này đã được liên kết với một tài khoản SmartWater khác. "
                    "Hãy hủy liên kết cũ trên web (/profile) hoặc dùng lệnh /unlink trước.",
                )
            elif err == "account_inactive":
                self._send(actual_chat, "⛔ Tài khoản SmartWater đang bị khóa hoặc ngừng hoạt động.")
            else:
                self._send(
                    actual_chat,
                    "⛔ Mã liên kết không hợp lệ, đã sử dụng hoặc đã hết hạn. "
                    "Vui lòng tạo mã mới trên trang Hồ sơ (/profile).",
                )
            return

        role = str(outcome.get("role") or "user")
        write_roles = getattr(self.access, "write_roles", frozenset({"admin", "manager"}))
        perm_text = "xem và điều khiển bơm" if role in write_roles else "chỉ xem"
        scope_text = "nhóm" if chat_type in ("group", "supergroup") else "trò chuyện riêng"
        label = f" ({chat_title})" if chat_title else ""
        self._send(
            actual_chat,
            (
                f"✅ Đã liên kết SmartWater với {scope_text}{label}!\n"
                f"• Vai trò: {role} ({perm_text})\n"
                f"• Bạn có thể tùy chỉnh bộ lọc cảnh báo hoặc hủy liên kết tại trang Hồ sơ (/profile).\n"
                f"• Gõ /help để xem danh sách lệnh."
            ),
        )

    def _handle_unlink_command(
        self,
        *,
        chat: Mapping[str, Any],
        from_user: Optional[Mapping[str, Any]],
        sender_chat: Optional[Any],
        reply_chat_id: str,
    ) -> None:
        from src.adapters.telegram_access import normalize_telegram_user_id

        actual_chat = normalize_chat_id(chat.get("id"))
        if not actual_chat:
            return
        if sender_chat is not None or (isinstance(from_user, Mapping) and from_user.get("is_bot") is True):
            return
        tg_user_id = normalize_telegram_user_id(from_user.get("id") if isinstance(from_user, Mapping) else None)
        if not tg_user_id:
            return
        if not self._supports_self_link():
            self._send(actual_chat, "⛔ Tính năng hủy liên kết động chưa được cấu hình trên máy chủ.")
            return
        should_lookup = getattr(self.access, "should_lookup_chat", None)
        if callable(should_lookup) and not should_lookup(actual_chat):
            return
        try:
            removed = self.access.unlink_binding(tg_user_id, actual_chat)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Lỗi hủy liên kết Telegram (%s)", type(exc).__name__)
            self._send(actual_chat, "⛔ Không thể hủy liên kết lúc này. Vui lòng thử lại sau.")
            return
        if removed:
            self._send(actual_chat, "✅ Đã hủy liên kết tài khoản SmartWater khỏi chat này.")
        else:
            self._send(actual_chat, "ℹ️ Bạn chưa có liên kết SmartWater nào trong chat này.")

    def _dispatch_command(self, command: str, args: List[str], decision: AccessDecision) -> Optional[QueryResult]:
        now = self._now()
        if command in ("/start", "/help"):
            return QueryResult(_help_text())
        if command == "/status":
            if len(args) > 1:
                return QueryResult("Cú pháp: /status [gh01]")
            return query_status(self.factory, gh=args[0] if args else None, now=now)
        if command == "/zone":
            if len(args) != 2:
                return QueryResult("Cú pháp: /zone gh01 z1")
            return query_zone(self.factory, args[0], args[1], can_control=decision.can_control, now=now)
        if command == "/alerts":
            if len(args) > 1:
                return QueryResult("Cú pháp: /alerts [gh01]")
            return query_alerts(self.factory, gh=args[0] if args else None, now=now)
        if command == "/pipeline":
            if args:
                return QueryResult("Cú pháp: /pipeline")
            return query_pipeline(self.factory, now=now)
        if command == "/report":
            if len(args) > 1:
                return QueryResult("Cú pháp: /report [gh01]")
            return query_report(self.factory, gh=args[0] if args else None, now=now)
        return QueryResult("Lệnh chưa hỗ trợ.\n\n" + _help_text())

    def _handle_callback(self, callback: Mapping[str, Any], expected_chat_id: str) -> None:
        callback_id = callback.get("id")
        data = callback.get("data")
        message = callback.get("message")
        chat = message.get("chat") if isinstance(message, Mapping) else None
        chat_id = chat.get("id") if isinstance(chat, Mapping) else None
        from_user = callback.get("from")
        user_id = from_user.get("id") if isinstance(from_user, Mapping) else None
        reply_chat_id = normalize_chat_id(chat_id) or expected_chat_id

        if not isinstance(data, str) or not data:
            self._answer_callback(callback_id, "Dữ liệu nút không hợp lệ.")
            return

        if data.startswith("cmd:"):
            decision = self.access.authorize(
                chat_id=chat_id,
                user_id=user_id,
                expected_chat_id=expected_chat_id,
                require_control=False,
                from_user=from_user if isinstance(from_user, Mapping) else None,
            )
            if not decision.allowed:
                self._answer_callback(callback_id, decision.message)
                return
            self._handle_query_callback(callback_id, data, reply_chat_id, decision)
            return

        if data.startswith("pmp:ask:"):
            self._handle_pump_ask(callback_id, data, chat_id, user_id, from_user, expected_chat_id)
            return

        if data.startswith("pmp:ok:"):
            nonce = data[len("pmp:ok:"):]
            self._handle_pump_confirm(callback_id, nonce, chat_id, user_id, from_user, expected_chat_id)
            return

        if data.startswith("pmp:no:"):
            nonce = data[len("pmp:no:"):]
            self._handle_pump_cancel(callback_id, nonce, chat_id, user_id, from_user, expected_chat_id)
            return

        self._answer_callback(callback_id, "Thao tác không được hỗ trợ.")

    def _handle_query_callback(
        self,
        callback_id: Optional[str],
        data: str,
        expected_chat_id: str,
        decision: AccessDecision,
    ) -> None:
        parts = data.split(":")
        kind = parts[1] if len(parts) > 1 else ""
        now = self._now()
        result: Optional[QueryResult] = None
        if kind == "status" and len(parts) in (2, 3):
            result = query_status(self.factory, gh=parts[2] if len(parts) == 3 else None, now=now)
        elif kind == "zone" and len(parts) == 4:
            result = query_zone(self.factory, parts[2], parts[3], can_control=decision.can_control, now=now)
        elif kind == "alerts" and len(parts) in (2, 3):
            result = query_alerts(self.factory, gh=parts[2] if len(parts) == 3 else None, now=now)
        elif kind == "pipeline" and len(parts) == 2:
            result = query_pipeline(self.factory, now=now)
        elif kind == "report" and len(parts) in (2, 3):
            result = query_report(self.factory, gh=parts[2] if len(parts) == 3 else None, now=now)

        if result is None:
            self._answer_callback(callback_id, "Yêu cầu tra cứu không hợp lệ.")
            return
        self._answer_callback(callback_id, "Đã cập nhật.")
        self._send(expected_chat_id, result.text, reply_markup=result.reply_markup)

    def _handle_pump_ask(
        self,
        callback_id: Optional[str],
        data: str,
        chat_id: Any,
        user_id: Any,
        from_user: Any,
        expected_chat_id: str,
    ) -> None:
        parts = data.split(":")
        if len(parts) != 6:
            self._answer_callback(callback_id, "Yêu cầu điều khiển không hợp lệ.")
            return
        _, _, gh, zone, action, raw_duration = parts
        if not _valid_gh(gh) or not _valid_zone(zone) or action not in ("on", "off"):
            self._answer_callback(callback_id, "Tham số điều khiển bơm không hợp lệ.")
            return
        if action == "on":
            if not raw_duration.isdigit() or int(raw_duration) not in ALLOWED_ON_DURATIONS:
                self._answer_callback(callback_id, "Thời lượng bật bơm chỉ hỗ trợ 1 phút hoặc 5 phút.")
                return
            duration_s: Optional[int] = int(raw_duration)
        else:
            if raw_duration != "0":
                self._answer_callback(callback_id, "Tham số tắt bơm không hợp lệ.")
                return
            duration_s = None

        decision = self.access.authorize(
            chat_id=chat_id,
            user_id=user_id,
            expected_chat_id=expected_chat_id,
            require_control=True,
            from_user=from_user if isinstance(from_user, Mapping) else None,
        )
        if not decision.allowed:
            self._answer_callback(callback_id, decision.message)
            return

        reply_chat_id = normalize_chat_id(chat_id)
        if not reply_chat_id:
            self._answer_callback(callback_id, "Chat này không được phép sử dụng bot vận hành.")
            return

        if action == "on":
            safety = check_zone_pump_on_safety(self.factory, gh, zone, now=self._now())
            if not safety.allow_on:
                self._answer_callback(callback_id, "Không gợi ý bật bơm do trạng thái hiện tại.")
                detail = "\n".join(f"• {reason}" for reason in safety.reasons[:4])
                self._send(
                    reply_chat_id,
                    f"⛔ Chưa cho phép bật bơm {gh}/{zone}:\n{detail}",
                    reply_markup={
                        "inline_keyboard": [
                            [
                                {"text": "🛑 Tắt bơm", "callback_data": f"pmp:ask:{gh}:{zone}:off:0"},
                                {"text": "🔄 Làm mới", "callback_data": f"cmd:zone:{gh}:{zone}"},
                            ]
                        ]
                    },
                )
                return

        nonce = secrets.token_hex(12)
        now_ts = self._now_ts()
        expires_at = now_ts + self.confirm_ttl_s
        idempotency_key = f"tg-{nonce}"
        record = {
            "nonce": nonce,
            "telegram_user_id": decision.telegram_user_id,
            "app_user_id": decision.app_user_id,
            "chat_id": reply_chat_id,
            "greenhouse_id": gh,
            "zone_id": zone,
            "action": action,
            "duration_s": "" if duration_s is None else str(duration_s),
            "idempotency_key": idempotency_key,
            "created_at": str(now_ts),
            "expires_at": str(expires_at),
            "status": "pending",
        }
        try:
            key = f"{CONFIRM_PREFIX}{nonce}"
            self.redis.hset(key, mapping=record)
            self.redis.expire(key, self.confirm_ttl_s)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không lưu được yêu cầu xác nhận bơm: %s", type(exc).__name__)
            self._answer_callback(callback_id, "Redis tạm lỗi, vui lòng thử lại.")
            return

        action_text = f"BẬT {duration_s // 60} phút ({duration_s} giây)" if action == "on" else "TẮT bơm"
        self._answer_callback(callback_id, f"Vui lòng xác nhận {action_text} cho {gh}/{zone}.")
        self._send(
            reply_chat_id,
            (
                f"❓ Xác nhận điều khiển bơm\n"
                f"• Zone: {gh}/{zone}\n"
                f"• Thao tác: {action_text}\n"
                f"• Người yêu cầu (Telegram ID): {decision.telegram_user_id}\n"
                f"• Hiệu lực: {self.confirm_ttl_s} giây (dùng một lần)"
            ),
            reply_markup={
                "inline_keyboard": [
                    [
                        {"text": "✅ Xác nhận", "callback_data": f"pmp:ok:{nonce}"},
                        {"text": "❌ Hủy", "callback_data": f"pmp:no:{nonce}"},
                    ]
                ]
            },
        )

    def _delete_confirm(self, key: str) -> None:
        try:
            self.redis.delete(key)
        except Exception:  # noqa: BLE001
            pass

    def _handle_pump_confirm(
        self,
        callback_id: Optional[str],
        nonce: str,
        chat_id: Any,
        user_id: Any,
        from_user: Any,
        expected_chat_id: str,
    ) -> None:
        if not NONCE_RE.fullmatch(nonce):
            self._answer_callback(callback_id, "Mã xác nhận không hợp lệ.")
            return

        # Xác minh người bấm và chat trước tiên (chưa tiêu thụ mã xác nhận).
        decision = self.access.authorize(
            chat_id=chat_id,
            user_id=user_id,
            expected_chat_id=expected_chat_id,
            require_control=True,
            from_user=from_user if isinstance(from_user, Mapping) else None,
        )
        if not decision.allowed:
            self._answer_callback(callback_id, decision.message)
            return

        key = f"{CONFIRM_PREFIX}{nonce}"
        try:
            rec = _decode_hash(self.redis.hgetall(key))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không đọc được mã xác nhận bơm: %s", type(exc).__name__)
            self._answer_callback(callback_id, "Redis tạm lỗi, vui lòng thử lại.")
            return

        if not rec:
            self._answer_callback(callback_id, "Yêu cầu xác nhận đã hết hạn hoặc không tồn tại.")
            return

        # Người khác bấm nút xác nhận -> từ chối nhưng không hủy yêu cầu của người tạo.
        norm_chat = normalize_chat_id(chat_id)
        if not norm_chat or rec.get("telegram_user_id") != decision.telegram_user_id or rec.get("chat_id") != norm_chat:
            self._answer_callback(callback_id, "Chỉ người tạo yêu cầu trong đúng chat mới được xác nhận.")
            return

        if rec.get("status") != "pending":
            self._answer_callback(callback_id, "Yêu cầu xác nhận này đã được xử lý.")
            return

        try:
            expires_at = float(rec.get("expires_at") or "0")
        except ValueError:
            expires_at = 0.0
        now_ts = self._now_ts()
        if now_ts > expires_at:
            self._delete_confirm(key)
            self._answer_callback(callback_id, "Yêu cầu xác nhận đã quá hạn.")
            return

        if rec.get("app_user_id") != decision.app_user_id:
            self._delete_confirm(key)
            self._answer_callback(callback_id, "Ánh xạ tài khoản đã thay đổi; vui lòng tạo lại yêu cầu.")
            return

        gh = rec.get("greenhouse_id", "")
        zone = rec.get("zone_id", "")
        action = rec.get("action", "")
        raw_duration = rec.get("duration_s", "")
        if not _valid_gh(gh) or not _valid_zone(zone) or action not in ("on", "off"):
            self._delete_confirm(key)
            self._answer_callback(callback_id, "Yêu cầu xác nhận không hợp lệ.")
            return
        if action == "on":
            if not raw_duration.isdigit() or int(raw_duration) not in ALLOWED_ON_DURATIONS:
                self._delete_confirm(key)
                self._answer_callback(callback_id, "Thời lượng trong yêu cầu xác nhận không hợp lệ.")
                return
            duration_s: Optional[int] = int(raw_duration)
        else:
            duration_s = None
            raw_duration = ""

        # Kiểm tra lại an toàn dữ liệu ngay trước khi gửi lệnh bật.
        if action == "on":
            safety = check_zone_pump_on_safety(self.factory, gh, zone, now=self._now())
            if not safety.allow_on:
                self._delete_confirm(key)
                self._answer_callback(callback_id, "Điều kiện an toàn đã đổi; đã hủy lệnh bật bơm.")
                detail = "\n".join(f"• {reason}" for reason in safety.reasons[:4])
                self._send(
                    norm_chat,
                    f"⛔ Đã chặn lệnh bật bơm {gh}/{zone} lúc xác nhận:\n{detail}",
                    reply_markup={
                        "inline_keyboard": [
                            [
                                {"text": "🛑 Tắt bơm", "callback_data": f"pmp:ask:{gh}:{zone}:off:0"},
                                {"text": "🔄 Làm mới", "callback_data": f"cmd:zone:{gh}:{zone}"},
                            ]
                        ]
                    },
                )
                return

        if not self._has_active_lease():
            self._answer_callback(callback_id, "Bot đang chuyển worker, vui lòng thử lại.")
            return

        try:
            reply = [
                _text(v)
                for v in self._consume_confirm_script(
                    keys=[key],
                    args=[
                        decision.telegram_user_id,
                        norm_chat,
                        decision.app_user_id,
                        gh,
                        zone,
                        action,
                        raw_duration,
                        str(now_ts),
                        str(self.consumed_confirm_ttl_s),
                    ],
                )
            ]
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không tiêu thụ được mã xác nhận bơm: %s", type(exc).__name__)
            self._answer_callback(callback_id, "Redis tạm lỗi, vui lòng thử lại.")
            return

        outcome = reply[0] if reply else "missing"
        if outcome == "already_used":
            self._answer_callback(callback_id, "Yêu cầu xác nhận này đã được xử lý.")
            return
        if outcome == "expired":
            self._answer_callback(callback_id, "Yêu cầu xác nhận đã quá hạn.")
            return
        if outcome == "mismatch":
            self._answer_callback(callback_id, "Yêu cầu xác nhận không khớp với người gửi hoặc nội dung.")
            return
        if outcome != "ok":
            self._answer_callback(callback_id, "Yêu cầu xác nhận đã hết hạn hoặc không tồn tại.")
            return

        idempotency_key = (reply[1] if len(reply) > 1 and reply[1] else "") or f"tg-{nonce}"
        self._dispatch_pump_command(
            callback_id=callback_id,
            expected_chat_id=norm_chat,
            gh=gh,
            zone=zone,
            action=action,
            duration_s=duration_s,
            idempotency_key=idempotency_key,
            app_user_id=decision.app_user_id,
        )

    def _dispatch_pump_command(
        self,
        callback_id: Optional[str],
        expected_chat_id: str,
        gh: str,
        zone: str,
        action: str,
        duration_s: Optional[int],
        idempotency_key: str,
        app_user_id: Optional[str] = None,
    ) -> None:
        try:
            service = self.factory.create_pump_command_service()
            # Audit Log ghi lệnh này là của kênh Telegram và tài khoản ứng dụng đã được xác minh lúc xác nhận
            # (không phải ID Telegram); thiếu hai tham số này thì nhật ký ghi source="unknown", user_id=None.
            sent = service.send(
                gh,
                zone,
                action,
                duration_s,
                actor="user",
                idempotency_key=idempotency_key,
                audit_source="telegram",
                audit_user_id=app_user_id,
            )
        except PumpCommandConflict as exc:
            self._answer_callback(callback_id, "Không gửi được lệnh do xung đột quyền điều khiển.")
            self._send(expected_chat_id, f"⛔ Không gửi được lệnh bơm {gh}/{zone}: {exc}")
            return
        except PumpCommandError as exc:
            self._answer_callback(callback_id, "Lệnh bơm không hợp lệ.")
            self._send(expected_chat_id, f"⛔ Lệnh bơm không hợp lệ: {exc}")
            return
        except DEPENDENCY_ERRORS as exc:
            self._answer_callback(callback_id, "Hệ thống điều khiển tạm chưa sẵn sàng.")
            self._send(expected_chat_id, f"⛔ Không gửi được lệnh bơm {gh}/{zone} (dịch vụ tạm gián đoạn): {exc}")
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Gửi lệnh bơm lỗi (%s)", type(exc).__name__)
            self._answer_callback(callback_id, "Gửi lệnh bơm thất bại.")
            self._send(expected_chat_id, f"❌ Gửi lệnh bơm {gh}/{zone} thất bại ({type(exc).__name__}).")
            return

        command_id = _text((sent or {}).get("command_id"))
        current: Optional[Mapping[str, Any]] = None
        if command_id:
            try:
                current = self.factory.command_status_reader().get(command_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Không đọc được trạng thái lệnh %s (%s)", command_id, type(exc).__name__)

        effective = current or sent or {}
        status = _text(effective.get("status")) or "pending"
        self._answer_callback(callback_id, "Đã gửi lệnh bơm.")
        self._send(
            expected_chat_id,
            format_command_result(
                effective,
                command_id=command_id or "chưa rõ",
                fallback_gh=gh,
                fallback_zone=zone,
                fallback_action=action,
                fallback_duration_s=duration_s,
            ),
        )

        if command_id and status not in TERMINAL_COMMAND_STATUSES:
            self._spawn_feedback_watcher(expected_chat_id, command_id, gh, zone, action, duration_s)

    def _spawn_feedback_watcher(
        self,
        chat_id: str,
        command_id: str,
        gh: str,
        zone: str,
        action: str,
        duration_s: Optional[int],
    ) -> None:
        with self._watchers_lock:
            self._watchers = {t for t in self._watchers if t.is_alive()}
            if len(self._watchers) >= self.max_watchers:
                logger.warning("Quá số luồng theo dõi phản hồi bơm; bỏ theo dõi tự động cho %s", command_id)
                return

        def _watch() -> None:
            deadline = self._now_ts() + self.feedback_wait_s
            try:
                while not self._stop_event.wait(self.feedback_poll_interval_s):
                    enabled_now, _ = self._snapshot()
                    if not enabled_now:
                        return
                    try:
                        latest = self.factory.command_status_reader().get(command_id)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Đọc phản hồi lệnh %s lỗi (%s)", command_id, type(exc).__name__)
                        latest = None
                    if isinstance(latest, Mapping) and _text(latest.get("status")) in TERMINAL_COMMAND_STATUSES:
                        self._send(
                            chat_id,
                            format_command_result(
                                latest,
                                command_id=command_id,
                                fallback_gh=gh,
                                fallback_zone=zone,
                                fallback_action=action,
                                fallback_duration_s=duration_s,
                            ),
                        )
                        return
                    if self._now_ts() >= deadline:
                        self._send(
                            chat_id,
                            (
                                f"⏳ Hết thời gian theo dõi nhưng thiết bị chưa xác nhận cuối cùng.\n"
                                f"• Zone: {gh}/{zone}\n"
                                f"• Mã lệnh: {command_id}\n"
                                f"Vui lòng kiểm tra lại bằng /zone {gh} {zone}."
                            ),
                        )
                        return
            finally:
                with self._watchers_lock:
                    self._watchers.discard(threading.current_thread())

        watcher = threading.Thread(target=_watch, name=f"telegram-cmd-{command_id[:8]}", daemon=True)
        with self._watchers_lock:
            self._watchers.add(watcher)
        watcher.start()

    def _handle_pump_cancel(
        self,
        callback_id: Optional[str],
        nonce: str,
        chat_id: Any,
        user_id: Any,
        from_user: Any,
        expected_chat_id: str,
    ) -> None:
        if not NONCE_RE.fullmatch(nonce):
            self._answer_callback(callback_id, "Mã xác nhận không hợp lệ.")
            return

        decision = self.access.authorize(
            chat_id=chat_id,
            user_id=user_id,
            expected_chat_id=expected_chat_id,
            require_control=False,
            from_user=from_user if isinstance(from_user, Mapping) else None,
        )
        if not decision.allowed:
            self._answer_callback(callback_id, decision.message)
            return

        key = f"{CONFIRM_PREFIX}{nonce}"
        norm_chat = normalize_chat_id(chat_id)
        if not norm_chat:
            self._answer_callback(callback_id, "Chat này không được phép sử dụng bot vận hành.")
            return
        try:
            reply = [
                _text(v)
                for v in self._cancel_confirm_script(
                    keys=[key],
                    args=[decision.telegram_user_id, norm_chat],
                )
            ]
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không hủy được yêu cầu xác nhận: %s", type(exc).__name__)
            self._answer_callback(callback_id, "Redis tạm lỗi, vui lòng thử lại.")
            return

        outcome = reply[0] if reply else "missing"
        if outcome == "mismatch":
            self._answer_callback(callback_id, "Chỉ người tạo yêu cầu trong đúng chat mới được hủy.")
            return
        if outcome == "already_used":
            self._answer_callback(callback_id, "Yêu cầu xác nhận này đã được xử lý.")
            return
        if outcome != "ok":
            self._answer_callback(callback_id, "Yêu cầu đã hết hạn hoặc đã được hủy.")
            return
        self._answer_callback(callback_id, "Đã hủy yêu cầu.")
        self._send(norm_chat, "Đã hủy yêu cầu điều khiển bơm.")
