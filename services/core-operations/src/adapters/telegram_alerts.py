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
from typing import Any, Callable, Dict, Mapping, Optional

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


@dataclass
class _Entry:
    alert: dict
    record: _Record
    dedupe_key: str


@dataclass
class _Batch:
    key: tuple
    created_at: float
    entries: list = field(default_factory=list)
    next_attempt: float = 0.0
    failed: bool = False


@dataclass
class _Partition:
    next_offset: Optional[int] = None
    committed_offset: Optional[int] = None
    completed: dict = field(default_factory=dict)


class TelegramAlertRunner(threading.Thread):
    def __init__(self, *, client, redis, consumer_factory: Callable[[], Any], settings, keyboard_for=None,
                 batch_window_s: float = 4.0, stale_after_s: float = 600.0, dedupe_ttl_s: int = 7 * 86400,
                 min_send_interval_s: float = 1.0, error_backoff_s: float = 5.0, poll_timeout_s: float = 1.0,
                 max_items: int = 5, max_message_chars: int = 4000, clock: Callable[[], datetime] = utc_now,
                 monotonic: Callable[[], float] = time.monotonic, replay_greenhouses=None):
        super().__init__(name="telegram-alerts", daemon=True)
        self.client = client
        self.redis = redis
        self.consumer_factory = consumer_factory
        self.settings = settings
        self.keyboard_for = keyboard_for
        self.batch_window_s = float(batch_window_s)
        self.stale_after_s = float(stale_after_s)
        self.dedupe_ttl_s = int(dedupe_ttl_s)
        self.min_send_interval_s = float(min_send_interval_s)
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
        self._next_send_at = 0.0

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
                if not snapshot["enabled"] or not snapshot["chat_id"]:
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

    def _accept(self, record: _Record, snapshot: Mapping[str, Any]) -> str:
        self._track(record)
        alert = self._decode(record.message.value())
        if alert is None or not self._valid(alert):
            self._mark_done(record)
            return "invalid"
        if not self._eligible(alert, snapshot):
            self._mark_done(record)
            return "filtered"
        dedupe_key = self._dedupe_key(alert)
        if self.redis.get(dedupe_key) is not None:
            self._mark_done(record)
            return "duplicate"
        if dedupe_key in self._pending_dedupe:
            self._mark_done(record)
            return "pending_duplicate"
        key = (alert["greenhouse_id"], alert.get("zone_id"), alert["rule"], alert["transition"])
        batch = self._batches.get(key)
        if batch is None:
            batch = _Batch(key=key, created_at=self._monotonic())
            self._batches[key] = batch
        batch.entries.append(_Entry(alert=alert, record=record, dedupe_key=dedupe_key))
        self._pending_dedupe[dedupe_key] = batch
        return "batched"

    def _flush_ready(self, snapshot: Mapping[str, Any]) -> float:
        while self._batches and not self._stop_event.is_set():
            batch = min(self._batches.values(), key=lambda item: item.created_at)
            now = self._monotonic()
            available_at = max(batch.created_at + self.batch_window_s, batch.next_attempt, self._next_send_at)
            if now < available_at:
                return available_at - now
            entries = [entry for entry in batch.entries if self._eligible(entry.alert, snapshot)]
            if not entries:
                self._finish_batch(batch)
                continue
            try:
                self._send(batch, entries, snapshot["chat_id"])
            except TelegramError as exc:
                delay = exc.retry_after_s if exc.retry_after_s is not None else self.error_backoff_s
                batch.next_attempt = self._monotonic() + max(0.0, delay)
                batch.failed = True
                self._next_send_at = max(self._next_send_at, batch.next_attempt)
                logger.warning("Gửi cảnh báo Telegram lỗi (retryable=%s), thử lại sau %s giây: %s",
                               exc.retryable, delay, exc)
                return max(0.0, delay)
            except Exception:
                batch.next_attempt = self._monotonic() + self.error_backoff_s
                batch.failed = True
                logger.exception("Gửi cảnh báo Telegram gặp lỗi không xác định; thử lại")
                return self.error_backoff_s
            for entry in entries:
                self.redis.set(entry.dedupe_key, "1", ex=self.dedupe_ttl_s, nx=True)
            self._finish_batch(batch)
            self._next_send_at = max(self._next_send_at, self._monotonic() + self.min_send_interval_s)
        return self.poll_timeout_s

    def _send(self, batch: _Batch, entries, chat_id: str) -> None:
        alerts = [entry.alert for entry in entries]
        text = self._format_batch(batch.key, alerts)
        zone = batch.key[1]
        reply_markup = None
        if zone is not None and self.keyboard_for is not None:
            try:
                reply_markup = self.keyboard_for(batch.key[0], zone)
            except Exception:
                logger.exception("Tạo bàn phím cảnh báo Telegram lỗi; gửi tin không có nút")
        self.client.send_message(chat_id, text, reply_markup=reply_markup)

    def _finish_batch(self, batch: _Batch) -> None:
        self._batches.pop(batch.key, None)
        for entry in batch.entries:
            self._pending_dedupe.pop(entry.dedupe_key, None)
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
    def _dedupe_key(alert: Mapping[str, Any]) -> str:
        identity = "\0".join((alert["alert_id"], alert["transition"], alert["event_time"]))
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
