"""Đọc ``iot.alerts`` và gửi cảnh báo Telegram theo chế độ at-least-once.

Nếu tiến trình chết sau khi Telegram nhận tin nhưng trước khi Redis ghi dấu (do đó cũng chưa
commit Kafka), tin có thể được gửi lại khi khởi động. Không ghi dấu đã gửi trước xác nhận Telegram.
"""
import hashlib
import json
import logging
import math
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from .telegram_client import TelegramError

logger = logging.getLogger(__name__)

TOPIC = "iot.alerts"
TRANSITIONS = ("opened", "changed", "resolved")
SEVERITIES = ("warning", "critical")
# compose.yaml: Intel Lab mặc định gh11–gh13, AGC 2019 mặc định gh21–gh22.
REPLAY_GREENHOUSES = frozenset({"gh11", "gh12", "gh13", "gh21", "gh22"})
RULE_LABEL = {
    "threshold": "vượt ngưỡng",
    "out_of_range": "giá trị ngoài khoảng hợp lệ",
    "stuck_sensor": "cảm biến đứng giá trị",
    "device_silent": "thiết bị không gửi dữ liệu",
    "pump_no_flow": "bơm chạy nhưng không có lưu lượng",
    "leak": "nghi rò rỉ khi bơm tắt",
}
TRANSITION_LABEL = {"opened": "CẢNH BÁO MỚI", "changed": "CẢNH BÁO THAY ĐỔI", "resolved": "ĐÃ PHỤC HỒI"}
SEVERITY_LABEL = {"warning": "Cảnh báo", "critical": "Nguy hiểm"}
ALERT_ID_RE = re.compile(r"^[0-9a-f]{24}$")
_MODULE_PATH = Path(__file__).resolve()
_ROOT = _MODULE_PATH.parents[4] if len(_MODULE_PATH.parents) > 4 else _MODULE_PATH.parents[-1]


def _load_schema_rules() -> Optional[tuple]:
    for path in (Path("/app/contracts/schemas/alert.v1.schema.json"),
                 _ROOT / "packages" / "contracts" / "schemas" / "alert.v1.schema.json"):
        try:
            schema = json.loads(path.read_text(encoding="utf-8"))
            return tuple(schema["properties"]["rule"]["enum"])
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return None


def _load_catalog() -> Dict[str, dict]:
    for path in (Path("/app/contracts/sensor_catalog.json"),
                 _ROOT / "packages" / "contracts" / "sensor_catalog.json"):
        try:
            catalog = json.loads(path.read_text(encoding="utf-8"))
            return {item["sensor_type"]: item for item in catalog["sensors"]}
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return {}


ALERT_RULES = _load_schema_rules()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_event_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _format_number(value: Any, unit: str = "") -> str:
    if value is None:
        return "không có dữ liệu"
    return f"{value:g}{(' ' + unit) if unit else ''}"


@dataclass(eq=False)
class _Record:
    message: Any
    topic: str
    partition: int
    offset: int
    pending_count: int = 0


@dataclass
class _Entry:
    alert: dict
    record: _Record
    dedupe_key: str
    chat_id: str


@dataclass
class _Batch:
    key: tuple
    chat_id: str
    created_at: float
    entries: list = field(default_factory=list)
    next_attempt: float = 0.0
    failed: bool = False


@dataclass
class _Partition:
    next_offset: Optional[int] = None
    committed_offset: Optional[int] = None
    completed: dict = field(default_factory=dict)


# Phân loại lỗi khi gửi tới một chat:
# - Lỗi riêng của chat, nhận ra được mã (mọi 403, và 400 kiểu "chat not found"/thiếu quyền): bỏ lô của chat đó,
#   đánh dấu liên kết hỏng trên auth và tạm bỏ qua chat ở máy trong broken_chat_cooldown_s.
# - 400 khác (trừ khi có migrate_to_chat_id): tin do mình tạo nên gửi lại vẫn lỗi; chỉ bỏ lô của chat đó,
#   không đánh dấu liên kết vì chưa chắc chat hỏng.
# - Lỗi chung (401, 429, 5xx, timeout, mất mạng, lỗi không xác định): giữ cơ chế tạm dừng toàn bộ và thử lại.
DEFAULT_GLOBAL_MIN_SEND_INTERVAL_S = 1.0 / 25.0
DEFAULT_BROKEN_CHAT_COOLDOWN_S = 60.0
MAX_MIGRATION_HOPS = 3


def _classify_per_chat_error(exc: TelegramError) -> Optional[Tuple[str, str]]:
    if exc.retryable or exc.status in (401, 429) or exc.status is None:
        return None
    desc = str(exc).lower()
    if exc.status == 403:
        if "kicked" in desc or "not a member" in desc:
            return "bot_kicked", "Bot đã bị xóa khỏi nhóm hoặc không còn là thành viên."
        if "blocked" in desc:
            return "bot_blocked", "Người dùng đã chặn bot Telegram."
        if "group chat was deactivated" in desc:
            return "chat_deactivated", "Nhóm Telegram đã bị giải tán hoặc vô hiệu hóa."
        if "user is deactivated" in desc:
            return "user_deactivated", "Tài khoản Telegram đã ngừng hoạt động."
        if "no rights" in desc or "not enough rights" in desc or "chat_write_forbidden" in desc:
            return "no_send_rights", "Bot không có quyền gửi tin nhắn trong nhóm này."
        return "forbidden", "Bot không thể gửi tin tới cuộc trò chuyện này (HTTP 403)."
    if exc.status == 400:
        if "chat not found" in desc or "peer_id_invalid" in desc or "chat_id is empty" in desc:
            return "chat_not_found", "Không tìm thấy cuộc trò chuyện Telegram."
        if "group chat was deactivated" in desc:
            return "chat_deactivated", "Nhóm Telegram đã bị giải tán hoặc vô hiệu hóa."
        if "no rights" in desc or "not enough rights" in desc or "chat_write_forbidden" in desc:
            return "no_send_rights", "Bot không có quyền gửi tin nhắn trong nhóm này."
        if "kicked" in desc or "not a member" in desc:
            return "bot_kicked", "Bot đã bị xóa khỏi nhóm hoặc không còn là thành viên."
        if "user is deactivated" in desc:
            return "user_deactivated", "Tài khoản Telegram đã ngừng hoạt động."
    return None


class TelegramAlertRunner(threading.Thread):
    def __init__(self, *, client, redis, consumer_factory: Callable[[], Any], settings, keyboard_for=None,
                 targets_provider: Optional[Callable[[], list]] = None, targets_ttl_s: float = 15.0,
                 chat_migrator: Optional[Callable[[str, str], Any]] = None,
                 chat_error_reporter: Optional[Callable[[str, str, str], Any]] = None,
                 broken_chat_cooldown_s: float = DEFAULT_BROKEN_CHAT_COOLDOWN_S,
                 batch_window_s: float = 4.0, stale_after_s: float = 600.0, dedupe_ttl_s: int = 7 * 86400,
                 min_send_interval_s: float = 1.0, global_min_send_interval_s: Optional[float] = None,
                 error_backoff_s: float = 5.0, poll_timeout_s: float = 1.0,
                 max_items: int = 5, max_message_chars: int = 4000, clock: Callable[[], datetime] = utc_now,
                 monotonic: Callable[[], float] = time.monotonic, replay_greenhouses=None):
        super().__init__(name="telegram-alerts", daemon=True)
        self.client = client
        self.redis = redis
        self.consumer_factory = consumer_factory
        self.settings = settings
        self.keyboard_for = keyboard_for
        self.targets_provider = targets_provider
        self.targets_ttl_s = max(0.0, float(targets_ttl_s))
        self.chat_migrator = chat_migrator
        self.chat_error_reporter = chat_error_reporter
        self.broken_chat_cooldown_s = max(0.0, float(broken_chat_cooldown_s))
        self.batch_window_s = float(batch_window_s)
        self.stale_after_s = float(stale_after_s)
        self.dedupe_ttl_s = int(dedupe_ttl_s)
        self.min_send_interval_s = float(min_send_interval_s)
        if global_min_send_interval_s is None:
            self.global_min_send_interval_s = min(self.min_send_interval_s, DEFAULT_GLOBAL_MIN_SEND_INTERVAL_S)
        else:
            self.global_min_send_interval_s = max(0.0, float(global_min_send_interval_s))
        self.error_backoff_s = float(error_backoff_s)
        self.poll_timeout_s = float(poll_timeout_s)
        self.max_items = max(1, int(max_items))
        self.max_message_chars = min(4096, max(200, int(max_message_chars)))
        self._clock = clock
        self._monotonic = monotonic
        self.replay_greenhouses = frozenset(replay_greenhouses or REPLAY_GREENHOUSES)
        self._catalog = _load_catalog()
        self._stop_event = threading.Event()
        self._batches: Dict[tuple, _Batch] = {}
        self._partitions: Dict[tuple, _Partition] = {}
        self._pending_dedupe: Dict[str, _Batch] = {}
        # _next_send_at là cổng toàn cục (429/401 backoff + nhịp gửi toàn cục ~25 tin/giây);
        # _chat_next_send_at giới hạn nhịp min_send_interval_s theo từng chat riêng biệt.
        self._next_send_at = 0.0
        self._chat_next_send_at: Dict[str, float] = {}
        self._cached_dynamic_targets: list = []
        self._dynamic_targets_refresh_at = 0.0
        self._chat_redirects: Dict[str, str] = {}
        self._pending_migrations: Dict[str, str] = {}
        self._pending_migrations_retry_at = 0.0
        self._pending_delivery_errors: Dict[str, tuple] = {}
        self._pending_delivery_errors_retry_at = 0.0
        # chat_id -> mốc monotonic hết hạn tạm bỏ qua (chat vừa gặp lỗi riêng: bot bị xóa, bị chặn...).
        self._suppressed_chats: Dict[str, float] = {}

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        consumer = None
        try:
            while not self._stop_event.is_set():
                try:
                    snapshot = self._snapshot()
                except Exception:
                    logger.exception("Không đọc được cấu hình cảnh báo Telegram")
                    self._stop_event.wait(self.poll_timeout_s)
                    continue
                if not snapshot["enabled"] or (not snapshot["chat_id"] and self.targets_provider is None):
                    self._stop_event.wait(min(self.poll_timeout_s, 0.25))
                    continue
                try:
                    if consumer is None:
                        consumer = self.consumer_factory()
                        consumer.subscribe([TOPIC])
                        logger.info("Telegram alerts: đọc %s", TOPIC)
                    self._commit_ready(consumer)
                    delay = self._flush_ready(snapshot)
                    self._commit_ready(consumer)
                    if self._has_failed_batch():
                        self._stop_event.wait(max(0.001, delay))
                        continue
                    message = consumer.poll(min(self.poll_timeout_s, max(0.0, delay)))
                    if message is None:
                        continue
                    if message.error():
                        logger.warning("Telegram alerts Kafka: %s", message.error())
                        continue
                    self._process_with_retry(consumer, message, snapshot)
                except Exception:
                    logger.exception("Vòng xử lý cảnh báo Telegram lỗi")
                    self._stop_event.wait(self.error_backoff_s)
        finally:
            if consumer is not None:
                try:
                    self._commit_ready(consumer)
                except Exception:
                    logger.exception("Commit offset cảnh báo Telegram lúc dừng lỗi")
                consumer.close()

    def _process_with_retry(self, consumer, message, snapshot) -> None:
        record = self._record(message)
        while not self._stop_event.is_set():
            try:
                self._accept(record, snapshot)
                self._commit_ready(consumer)
                return
            except Exception:
                logger.exception("Đọc/chống trùng cảnh báo %s[%d]@%d lỗi; thử lại",
                                 record.topic, record.partition, record.offset)
                self._stop_event.wait(self.error_backoff_s)

    def _load_dynamic_targets(self) -> list:
        if self.targets_provider is None:
            return []
        now = self._monotonic()
        if now < self._dynamic_targets_refresh_at:
            return self._cached_dynamic_targets
        try:
            raw = self.targets_provider() or []
            parsed = []
            for item in raw:
                if not isinstance(item, Mapping):
                    continue
                chat_id = str(item.get("chatId") or item.get("chat_id") or "").strip()
                if not chat_id:
                    continue
                severities = item.get("severities", SEVERITIES)
                rules = item.get("rules", ALERT_RULES)
                greenhouses = item.get("greenhouses")
                gh_filter = None
                if isinstance(greenhouses, (list, tuple, set, frozenset)) and len(greenhouses) > 0:
                    gh_filter = frozenset(str(gh).strip().lower() for gh in greenhouses if str(gh).strip())
                parsed.append({
                    "chat_id": chat_id,
                    "severities": None if severities is None else frozenset(severities),
                    "rules": None if rules is None else frozenset(rules),
                    "notify_resolved": bool(item.get("notifyResolved", item.get("notify_resolved", True))),
                    "greenhouses": gh_filter,
                })
            self._cached_dynamic_targets = parsed
            self._dynamic_targets_refresh_at = now + self.targets_ttl_s
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không đọc được danh sách chat Telegram từ auth (%s)", type(exc).__name__)
            self._dynamic_targets_refresh_at = now + min(self.targets_ttl_s or 5.0, 5.0)
        return self._cached_dynamic_targets

    def _resolve_chat_id(self, chat_id: str) -> str:
        current = str(chat_id)
        seen = set()
        while current in self._chat_redirects and current not in seen:
            seen.add(current)
            nxt = self._chat_redirects[current]
            if not nxt or nxt == current:
                break
            current = nxt
        return current

    def _flush_pending_migrations(self) -> None:
        if not self._pending_migrations or self.chat_migrator is None:
            return
        now = self._monotonic()
        if now < self._pending_migrations_retry_at:
            return
        failed: Dict[str, str] = {}
        for old_id, new_id in list(self._pending_migrations.items()):
            try:
                self.chat_migrator(old_id, new_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Thử lại cập nhật migrate Telegram %s -> %s lỗi (%s)",
                               old_id, new_id, type(exc).__name__)
                failed[old_id] = new_id
        self._pending_migrations = failed
        if failed:
            self._pending_migrations_retry_at = now + max(1.0, self.error_backoff_s)

    def _flush_pending_delivery_errors(self) -> None:
        if not self._pending_delivery_errors or self.chat_error_reporter is None:
            return
        now = self._monotonic()
        if now < self._pending_delivery_errors_retry_at:
            return
        failed: Dict[str, tuple] = {}
        any_ok = False
        for chat_id, (error_code, error_message) in list(self._pending_delivery_errors.items()):
            try:
                self.chat_error_reporter(chat_id, error_code, error_message)
                any_ok = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("Thử lại đánh dấu lỗi gửi Telegram cho chat %s thất bại (%s)",
                               chat_id, type(exc).__name__)
                failed[chat_id] = (error_code, error_message)
        self._pending_delivery_errors = failed
        if any_ok:
            self._dynamic_targets_refresh_at = 0.0
        if failed:
            self._pending_delivery_errors_retry_at = now + max(1.0, self.error_backoff_s)

    def _is_chat_suppressed(self, chat_id: str) -> bool:
        until = self._suppressed_chats.get(chat_id)
        if until is None:
            return False
        if self._monotonic() >= until:
            self._suppressed_chats.pop(chat_id, None)
            return False
        return True

    def _report_chat_delivery_error(self, chat_id: str, error_code: str, error_message: str,
                                    legacy_chat_id: str, exc: TelegramError) -> None:
        # Tạm bỏ qua chat ở máy để không gọi Telegram/auth lặp lại cho từng lô trong lúc chờ auth cập nhật.
        if self.broken_chat_cooldown_s > 0:
            self._suppressed_chats[chat_id] = self._monotonic() + self.broken_chat_cooldown_s
        if legacy_chat_id and chat_id == legacy_chat_id:
            logger.error(
                "Nhóm vận hành TELEGRAM_CHAT_ID gặp lỗi gửi riêng (%s: %s); "
                "bỏ lô của chat này để không chặn các chat khác. Hãy kiểm tra lại bot/quyền trong nhóm.",
                error_code, exc,
            )
        else:
            logger.warning(
                "Bỏ qua cảnh báo cho chat %s do lỗi gửi riêng (%s): %s",
                chat_id, error_code, exc,
            )
        if self.chat_error_reporter is None:
            return
        if chat_id in self._pending_delivery_errors:
            # Đã xếp hàng chờ báo auth; _flush_pending_delivery_errors sẽ thử lại theo nhịp backoff.
            self._pending_delivery_errors[chat_id] = (error_code, error_message)
            return
        try:
            self.chat_error_reporter(chat_id, error_code, error_message)
            # Auth đã ngừng trả chat này trong danh sách đích; tải lại danh sách ở lần kế tiếp.
            self._dynamic_targets_refresh_at = 0.0
        except Exception as report_exc:  # noqa: BLE001
            logger.warning("Không đánh dấu được lỗi gửi Telegram cho chat %s trên auth (%s); sẽ thử lại",
                           chat_id, type(report_exc).__name__)
            self._pending_delivery_errors[chat_id] = (error_code, error_message)
            self._pending_delivery_errors_retry_at = self._monotonic() + max(1.0, self.error_backoff_s)

    def _register_chat_migration(self, old_chat_id: str, new_chat_id: str, legacy_chat_id: str) -> None:
        self._chat_redirects[old_chat_id] = new_chat_id
        self._pending_delivery_errors.pop(old_chat_id, None)
        self._dynamic_targets_refresh_at = 0.0
        if legacy_chat_id and self._resolve_chat_id(legacy_chat_id) == new_chat_id and old_chat_id == legacy_chat_id:
            logger.warning(
                "Nhóm vận hành TELEGRAM_CHAT_ID đã nâng cấp lên supergroup %s; "
                "tạm chuyển hướng tự động, hãy cập nhật biến môi trường TELEGRAM_CHAT_ID=%s.",
                new_chat_id, new_chat_id,
            )
        else:
            logger.info("Chat Telegram %s đã nâng cấp lên supergroup %s", old_chat_id, new_chat_id)
        if self.chat_migrator is None:
            return
        try:
            self.chat_migrator(old_chat_id, new_chat_id)
            self._pending_migrations.pop(old_chat_id, None)
        except Exception as exc:  # noqa: BLE001 - giữ redirect trong bộ nhớ và thử lưu DB lại sau
            logger.warning("Không lưu được migrate Telegram %s -> %s vào auth (%s); sẽ thử lại",
                           old_chat_id, new_chat_id, type(exc).__name__)
            self._pending_migrations[old_chat_id] = new_chat_id
            self._pending_migrations_retry_at = self._monotonic() + max(1.0, self.error_backoff_s)

    def _targets_by_chat(self, snapshot: Mapping[str, Any]) -> Dict[str, list]:
        grouped: Dict[str, list] = {}
        legacy_chat = snapshot.get("chat_id") or ""
        if legacy_chat:
            resolved_legacy = self._resolve_chat_id(legacy_chat)
            grouped.setdefault(resolved_legacy, []).append({
                "chat_id": resolved_legacy,
                "severities": snapshot["severities"],
                "rules": snapshot["rules"],
                "notify_resolved": snapshot["notify_resolved"],
                "greenhouses": None,
            })
        for target in self._load_dynamic_targets():
            resolved = self._resolve_chat_id(target["chat_id"])
            item = target if resolved == target["chat_id"] else {**target, "chat_id": resolved}
            grouped.setdefault(resolved, []).append(item)
        return grouped

    @staticmethod
    def _matches_target(alert: Mapping[str, Any], target: Mapping[str, Any]) -> bool:
        gh_filter = target.get("greenhouses")
        if gh_filter is not None and alert["greenhouse_id"].lower() not in gh_filter:
            return False
        severities = target.get("severities")
        if severities is not None and alert["severity"] not in severities:
            return False
        rules = target.get("rules")
        if rules is not None and alert["rule"] not in rules:
            return False
        if alert["transition"] == "resolved" and not target.get("notify_resolved", True):
            return False
        return True

    def _is_base_eligible(self, alert: Mapping[str, Any]) -> bool:
        if alert.get("source") in ("replay", "backfill") or alert.get("ingest_channel") in ("replay", "backfill"):
            return False
        if alert["greenhouse_id"] in self.replay_greenhouses:
            return False
        event_time = parse_event_time(alert["event_time"])
        return event_time is not None and event_time >= self._clock() - timedelta(seconds=self.stale_after_s)

    def _accept(self, record: _Record, snapshot: Mapping[str, Any]) -> str:
        self._track(record)
        alert = self._decode(record.message.value())
        if alert is None or not self._valid(alert):
            self._mark_done(record)
            return "invalid"
        if not self._is_base_eligible(alert):
            self._mark_done(record)
            return "filtered"

        targets = self._targets_by_chat(snapshot)
        matched_chats = [
            chat_id for chat_id, specs in targets.items()
            if not self._is_chat_suppressed(chat_id)
            and any(self._matches_target(alert, spec) for spec in specs)
        ]
        if not matched_chats:
            self._mark_done(record)
            return "filtered"

        accepted = 0
        had_duplicate = False
        for chat_id in matched_chats:
            dedupe_key = self._dedupe_key(alert, chat_id)
            if self.redis.get(dedupe_key) is not None or dedupe_key in self._pending_dedupe:
                had_duplicate = True
                continue
            key = (chat_id, alert["greenhouse_id"], alert.get("zone_id"), alert["rule"], alert["transition"])
            batch = self._batches.get(key)
            if batch is None:
                batch = _Batch(key=key, chat_id=chat_id, created_at=self._monotonic())
                self._batches[key] = batch
            batch.entries.append(_Entry(alert=alert, record=record, dedupe_key=dedupe_key, chat_id=chat_id))
            self._pending_dedupe[dedupe_key] = batch
            record.pending_count += 1
            accepted += 1

        if accepted == 0 and record.pending_count == 0:
            self._mark_done(record)
            return "duplicate" if had_duplicate else "filtered"
        return "batched"

    def _flush_ready(self, snapshot: Mapping[str, Any]) -> float:
        self._flush_pending_migrations()
        self._flush_pending_delivery_errors()
        legacy_chat_id = snapshot.get("chat_id") or ""
        while self._batches and not self._stop_event.is_set():
            now = self._monotonic()
            ready_batches = []
            soonest = None
            for batch in self._batches.values():
                effective_chat = self._resolve_chat_id(batch.chat_id)
                available_at = max(
                    batch.created_at + self.batch_window_s,
                    batch.next_attempt,
                    self._next_send_at,
                    self._chat_next_send_at.get(effective_chat, 0.0),
                )
                if now >= available_at:
                    ready_batches.append(batch)
                elif soonest is None or available_at < soonest:
                    soonest = available_at
            if not ready_batches:
                return max(0.0, (soonest - now)) if soonest is not None else self.poll_timeout_s

            batch = min(ready_batches, key=lambda item: item.created_at)
            target_chat_id = self._resolve_chat_id(batch.chat_id)
            targets = self._targets_by_chat(snapshot)
            chat_specs = targets.get(target_chat_id) or targets.get(batch.chat_id, ())
            entries = [
                entry for entry in batch.entries
                if self._is_base_eligible(entry.alert)
                and any(self._matches_target(entry.alert, spec) for spec in chat_specs)
            ]
            if not entries or self._is_chat_suppressed(target_chat_id):
                self._finish_batch(batch)
                continue

            attempted_chats = set()
            sent_ok = False
            skip_batch = False
            retry_delay: Optional[float] = None
            while len(attempted_chats) < MAX_MIGRATION_HOPS:
                if target_chat_id != batch.chat_id:
                    deduped_entries = []
                    for entry in entries:
                        alt_key = self._dedupe_key(entry.alert, target_chat_id)
                        pending_owner = self._pending_dedupe.get(alt_key)
                        if (pending_owner is not None and pending_owner is not batch) or (
                            self.redis.get(alt_key) is not None
                        ):
                            continue
                        deduped_entries.append(entry)
                    entries = deduped_entries
                    if not entries:
                        skip_batch = True
                        break
                attempted_chats.add(target_chat_id)
                try:
                    self._send(batch, entries, target_chat_id)
                    sent_ok = True
                    break
                except TelegramError as exc:
                    migrate_to = str(exc.migrate_to_chat_id or "").strip()
                    if migrate_to and migrate_to not in attempted_chats and len(attempted_chats) < MAX_MIGRATION_HOPS:
                        self._register_chat_migration(target_chat_id, migrate_to, legacy_chat_id)
                        target_chat_id = migrate_to
                        continue
                    per_chat_error = _classify_per_chat_error(exc)
                    if per_chat_error is not None:
                        error_code, error_message = per_chat_error
                        self._report_chat_delivery_error(
                            target_chat_id, error_code, error_message, legacy_chat_id, exc
                        )
                        skip_batch = True
                        break
                    if exc.status == 400 and not exc.retryable:
                        logger.warning(
                            "Bỏ lô cảnh báo cho chat %s do Telegram từ chối yêu cầu (HTTP 400, gửi lại vẫn lỗi): %s",
                            target_chat_id, exc,
                        )
                        skip_batch = True
                        break
                    delay = exc.retry_after_s if exc.retry_after_s is not None else self.error_backoff_s
                    batch.next_attempt = self._monotonic() + max(0.0, delay)
                    batch.failed = True
                    if exc.status in (401, 429) or exc.retry_after_s is not None:
                        self._next_send_at = max(self._next_send_at, batch.next_attempt)
                    if exc.status == 401:
                        logger.error(
                            "Token Telegram không hợp lệ hoặc đã bị thu hồi (HTTP 401); giữ cảnh báo và thử lại sau %s giây: %s",
                            delay, exc,
                        )
                    else:
                        logger.warning(
                            "Gửi cảnh báo Telegram lỗi (status=%s, retryable=%s), thử lại sau %s giây: %s",
                            exc.status, exc.retryable, delay, exc,
                        )
                    retry_delay = max(0.0, delay)
                    break
                except Exception:
                    batch.next_attempt = self._monotonic() + self.error_backoff_s
                    batch.failed = True
                    logger.exception("Gửi cảnh báo Telegram gặp lỗi không xác định; thử lại")
                    retry_delay = self.error_backoff_s
                    break

            if skip_batch:
                self._finish_batch(batch)
                continue
            if not sent_ok:
                if len(ready_batches) == 1:
                    return retry_delay if retry_delay is not None else self.error_backoff_s
                continue

            for entry in entries:
                self.redis.set(entry.dedupe_key, "1", ex=self.dedupe_ttl_s, nx=True)
                if target_chat_id != entry.chat_id:
                    self.redis.set(self._dedupe_key(entry.alert, target_chat_id), "1", ex=self.dedupe_ttl_s, nx=True)
            self._finish_batch(batch)
            sent_at = self._monotonic()
            if self.min_send_interval_s > 0:
                self._chat_next_send_at[target_chat_id] = max(
                    self._chat_next_send_at.get(target_chat_id, 0.0),
                    sent_at + self.min_send_interval_s,
                )
                if len(self._chat_next_send_at) > 512:
                    self._chat_next_send_at = {
                        cid: ts for cid, ts in self._chat_next_send_at.items() if ts > sent_at
                    }
            if self.global_min_send_interval_s > 0:
                self._next_send_at = max(self._next_send_at, sent_at + self.global_min_send_interval_s)
        return self.poll_timeout_s

    def _send(self, batch: _Batch, entries, chat_id: str) -> None:
        alerts = [entry.alert for entry in entries]
        _, greenhouse_id, zone_id, rule, transition = batch.key
        text = self._format_batch((greenhouse_id, zone_id, rule, transition), alerts)
        reply_markup = None
        if zone_id is not None and self.keyboard_for is not None:
            try:
                reply_markup = self.keyboard_for(greenhouse_id, zone_id)
            except Exception:
                logger.exception("Tạo bàn phím cảnh báo Telegram lỗi; gửi tin không có nút")
        self.client.send_message(chat_id, text, reply_markup=reply_markup)

    def _finish_batch(self, batch: _Batch) -> None:
        self._batches.pop(batch.key, None)
        for entry in batch.entries:
            self._pending_dedupe.pop(entry.dedupe_key, None)
            if entry.record.pending_count > 0:
                entry.record.pending_count -= 1
            if entry.record.pending_count == 0:
                self._mark_done(entry.record)

    def _has_failed_batch(self) -> bool:
        return any(batch.failed for batch in self._batches.values())

    def _record(self, message) -> _Record:
        return _Record(message=message, topic=message.topic(), partition=int(message.partition()),
                       offset=int(message.offset()))

    def _track(self, record: _Record) -> None:
        key = (record.topic, record.partition)
        partition = self._partitions.setdefault(key, _Partition())
        if partition.next_offset is None:
            partition.next_offset = record.offset

    def _mark_done(self, record: _Record) -> None:
        self._track(record)
        partition = self._partitions[(record.topic, record.partition)]
        partition.completed[record.offset] = record

    def _commit_ready(self, consumer) -> None:
        for partition in self._partitions.values():
            if partition.next_offset is None:
                continue
            next_offset = partition.next_offset
            latest = None
            while next_offset in partition.completed:
                latest = partition.completed[next_offset]
                next_offset += 1
            if latest is None or partition.committed_offset == next_offset:
                continue
            consumer.commit(message=latest.message, asynchronous=False)
            for offset in range(partition.next_offset, next_offset):
                partition.completed.pop(offset, None)
            partition.next_offset = next_offset
            partition.committed_offset = next_offset

    def _snapshot(self) -> Dict[str, Any]:
        raw = self.settings() if callable(self.settings) else self.settings
        raw = raw or {}
        severities = raw.get("severities", SEVERITIES)
        rules = raw.get("rules", ALERT_RULES)
        return {
            "enabled": bool(raw.get("enabled", False)),
            "chat_id": str(raw.get("chat_id", "") or ""),
            "severities": None if severities is None else frozenset(severities),
            "rules": None if rules is None else frozenset(rules),
            "notify_resolved": bool(raw.get("notify_resolved", True)),
        }

    def _eligible(self, alert: Mapping[str, Any], snapshot: Mapping[str, Any]) -> bool:
        if alert.get("source") in ("replay", "backfill") or alert.get("ingest_channel") in ("replay", "backfill"):
            return False
        if alert["greenhouse_id"] in self.replay_greenhouses:
            return False
        if snapshot["severities"] is not None and alert["severity"] not in snapshot["severities"]:
            return False
        if snapshot["rules"] is not None and alert["rule"] not in snapshot["rules"]:
            return False
        if alert["transition"] == "resolved" and not snapshot["notify_resolved"]:
            return False
        event_time = parse_event_time(alert["event_time"])
        return event_time is not None and event_time >= self._clock() - timedelta(seconds=self.stale_after_s)

    @staticmethod
    def _decode(value) -> Optional[dict]:
        if isinstance(value, dict):
            return value
        try:
            decoded = json.loads(value)
            return decoded if isinstance(decoded, dict) else None
        except (TypeError, ValueError, UnicodeDecodeError):
            return None

    @staticmethod
    def _valid(alert: Mapping[str, Any]) -> bool:
        if alert.get("schema_version") != 1 or not ALERT_ID_RE.match(str(alert.get("alert_id") or "")):
            return False
        if alert.get("transition") not in TRANSITIONS or alert.get("severity") not in SEVERITIES:
            return False
        if ALERT_RULES is not None and alert.get("rule") not in ALERT_RULES:
            return False
        if not all(isinstance(alert.get(key), str) and alert.get(key)
                   for key in ("greenhouse_id", "device_id", "sensor_type")):
            return False
        if alert.get("zone_id") is not None and not isinstance(alert.get("zone_id"), str):
            return False
        if not all(alert.get(key) is None or _number(alert.get(key)) for key in ("value", "threshold")):
            return False
        return parse_event_time(alert.get("event_time")) is not None

    @staticmethod
    def _dedupe_key(alert: Mapping[str, Any], chat_id: str = "") -> str:
        parts = (alert["alert_id"], alert["transition"], alert["event_time"])
        if chat_id:
            parts = (*parts, str(chat_id))
        identity = "\0".join(parts)
        return "telegram:alert:sent:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def _format_batch(self, key: tuple, alerts: list) -> str:
        greenhouse_id, zone_id, rule, transition = key
        ordered = sorted(alerts, key=lambda alert: (alert["severity"] != "critical", alert["event_time"]))
        highest = "critical" if any(alert["severity"] == "critical" for alert in alerts) else "warning"
        location = f"Nhà kính: {greenhouse_id}" + (f" · Zone: {zone_id}" if zone_id else "")
        header = [f"{TRANSITION_LABEL[transition]} · {SEVERITY_LABEL[highest]}", location,
                  f"Luật: {RULE_LABEL.get(rule, rule)}"]
        if len(ordered) > 1:
            header.append(f"Tóm tắt: {len(ordered)} cảm biến")
        times = sorted(alert["event_time"] for alert in alerts)
        header.append("Thời điểm (UTC): " + (times[0] if times[0] == times[-1] else f"{times[0]} → {times[-1]}"))
        lines = header
        for alert in ordered[:self.max_items]:
            definition = self._catalog.get(alert["sensor_type"], {})
            label = definition.get("label", alert["sensor_type"])
            unit = definition.get("unit", "")
            lines.extend([
                "",
                f"Cảm biến: {label} ({alert['device_id']})",
                f"Mức độ: {SEVERITY_LABEL[alert['severity']]}",
                f"Giá trị: {_format_number(alert.get('value'), unit)}",
                f"Ngưỡng: {_format_number(alert.get('threshold'), unit)}",
            ])
        if len(ordered) > self.max_items:
            lines.extend(["", f"… và {len(ordered) - self.max_items} cảm biến khác trong cùng nhóm."])
        text = "\n".join(lines)
        if len(text) > self.max_message_chars:
            text = text[:self.max_message_chars - 1].rstrip() + "…"
        return text
