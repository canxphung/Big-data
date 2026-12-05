"""Uplink MQTT → Kafka: nhận tin, bọc envelope, ghi Kafka, ACK MQTT sau khi Kafka xác nhận.

Không import paho hay confluent-kafka: producer và hàm gửi ACK được truyền vào, nên unit test
chạy được với bản giả và không cần broker.

Luồng chạy:
- Luồng paho gọi `on_connect`/`on_disconnect`/`on_message`; `on_message` gọi `producer.produce`.
- Luồng chính gọi `pump()`: `producer.poll()` chạy callback giao Kafka, rồi gửi PUBACK theo thứ tự.

Lỗi không phục hồi được (Kafka từ chối record, lỗi fatal của idempotent producer, broker từ chối
subscribe, exception ngoài dự kiến) đặt `fatal`: bridge ngừng ACK và tiến trình thoát mã ≠ 0.
Tin chưa ACK vẫn nằm trong session trên broker, nên không mất tin; chạy lại sẽ nhận lại chúng.
"""
import logging
import threading
import time
from datetime import datetime, timezone
from functools import partial
from typing import Callable, Dict, Optional, Tuple

from .acks import AckTracker, Entry
from .config import BridgeConfig
from .envelope import build_envelope
from .metrics import Metrics

logger = logging.getLogger(__name__)

KAFKA_WARN_INTERVAL_S = 30.0


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class UplinkBridge:
    def __init__(self, config: BridgeConfig, producer, metrics: Optional[Metrics] = None,
                 clock: Callable[[], datetime] = utc_now,
                 monotonic: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.config = config
        self.producer = producer
        self.metrics = metrics or Metrics()
        self.tracker = AckTracker(monotonic)
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._send_ack: Optional[Callable[[int, int], object]] = None
        self._fatal_lock = threading.Lock()
        self.fatal: Optional[str] = None
        self.draining = False
        self._connected_once = False
        self._last_kafka_warn = float("-inf")

    def attach(self, send_ack: Callable[[int, int], object]) -> None:
        """`send_ack(mid, qos)`: thường là `paho Client.ack`."""
        self._send_ack = send_ack

    def fail(self, reason: str) -> None:
        with self._fatal_lock:
            if self.fatal is None:
                self.fatal = reason
                logger.critical("%s", reason)

    # --- MQTT (luồng paho) -------------------------------------------------------------

    def on_connect(self, session_present: bool) -> None:
        self.tracker.new_connection()
        first = not self._connected_once
        self._connected_once = True
        self.metrics.on_connected(session_present, first)
        if session_present:
            logger.info("MQTT đã kết nối, broker còn giữ session của %s", self.config.client_id)
        elif first:
            logger.info("MQTT đã kết nối, session mới cho %s (tin trước lần subscribe đầu tiên không được giữ)",
                        self.config.client_id)
        else:
            logger.error("MQTT nối lại nhưng broker không còn session của %s: tin gửi lúc bridge offline "
                         "có thể đã mất (session hết hạn hoặc broker mất dữ liệu)", self.config.client_id)

    def on_disconnect(self) -> None:
        self.tracker.new_connection()
        self.metrics.on_disconnected()

    def on_message(self, topic: str, payload: bytes, qos: int, retain: bool, dup: bool, mid: int) -> None:
        if topic.startswith("$SYS/"):
            self.metrics.on_sys(topic, payload)
            return
        if self.fatal or self.draining:
            return  # không ACK: broker giữ tin và gửi lại khi bridge chạy lại
        envelope = build_envelope(
            topic, payload, qos=qos, retain=retain, dup=dup, ingest_time=self._clock(),
            ingest_channel=self.config.ingest_channel, bridge_id=self.config.client_id,
            greenhouse_scope_key=self.config.greenhouse_scope_key,
            max_payload_bytes=self.config.max_payload_bytes,
        )
        entry = self.tracker.track(mid, qos)
        self.metrics.on_received(envelope.parse_error)
        kafka_topic = self.config.kafka_topic_for(topic)
        callback = partial(self._on_delivery, entry, self._monotonic(), kafka_topic)
        while True:
            try:
                self.producer.produce(kafka_topic, key=envelope.key, value=envelope.value,
                                      on_delivery=callback)
                return
            except BufferError:
                # Hàng đợi cục bộ của librdkafka đầy; luồng chính poll sẽ giải phóng. Với
                # receive_maximum giới hạn số tin chưa ACK, trường hợp này hầu như không xảy ra.
                if self.fatal or self.draining:
                    return
                self._sleep(0.05)
            except Exception as exc:  # noqa: BLE001 - mọi lỗi produce khác là không thử lại được
                self.fail(f"Kafka produce lỗi không thử lại được: {exc!r}")
                return

    # --- Kafka (luồng gọi poll) ---------------------------------------------------------

    def _on_delivery(self, entry: Entry, started: float, kafka_topic: str, err, _msg) -> None:
        if err is None:
            self.tracker.mark_delivered(entry)
            self.metrics.on_delivered(self._monotonic() - started)
        else:
            # message.timeout.ms=0 nên lỗi tạm thời (mất kết nối, leader đổi) được librdkafka tự
            # thử lại và không tới đây; lỗi tới đây là vĩnh viễn (topic không tồn tại, không quyền...).
            self.metrics.on_delivery_failed()
            self.fail(f"Kafka từ chối record (topic {kafka_topic}): {err}")

    def on_kafka_error(self, err) -> None:
        if err.fatal():
            self.fail(f"librdkafka báo lỗi fatal: {err}")
            return
        if err.name() == "_ALL_BROKERS_DOWN":
            self.metrics.set_kafka_up(False)
        now = self._monotonic()
        if now - self._last_kafka_warn >= KAFKA_WARN_INTERVAL_S:
            self._last_kafka_warn = now
            logger.warning("Kafka: %s; tin được giữ lại, chưa ACK MQTT (pending=%d)", err, self.tracker.pending())

    # --- Luồng chính --------------------------------------------------------------------

    def pump(self, timeout: float) -> Tuple[int, int]:
        self.producer.poll(timeout)
        if self._send_ack is None:
            return 0, 0
        acked, stale = self.tracker.release(self._send_ack)
        self.metrics.on_released(acked, stale)
        return acked, stale

    def drain(self, timeout_s: float) -> int:
        """Ngừng nhận tin mới, chờ Kafka xác nhận tin đang bay rồi ACK. Trả số record chưa giao."""
        self.draining = True
        remaining = self.producer.flush(timeout_s)
        self.pump(0)
        return remaining

    # --- Quan sát -----------------------------------------------------------------------

    def gauges(self) -> Dict[str, float]:
        oldest = self.tracker.oldest_age()
        return {
            "pending_messages": self.tracker.pending(),
            "pending_max": self.tracker.max_pending,
            "oldest_pending_seconds": round(oldest, 3) if oldest is not None else 0,
            "kafka_producer_queue": len(self.producer),
        }

    def health(self) -> Dict[str, object]:
        snap = self.metrics.snapshot()
        gauges = self.gauges()
        if self.fatal:
            status = "fatal"
        elif not snap["mqtt_connected"]:
            status = "mqtt_disconnected"
        else:
            status = "ok"  # Kafka ngừng không làm bridge "unhealthy": restart không giúp gì
        return {"status": status, "mqtt_connected": snap["mqtt_connected"], "kafka_up": snap["kafka_up"],
                "pending": gauges["pending_messages"], "oldest_pending_s": gauges["oldest_pending_seconds"],
                "fatal": self.fatal}

    def stats_line(self, previous: Dict[str, object], elapsed_s: float) -> Tuple[str, Dict[str, object]]:
        snap = self.metrics.snapshot()
        gauges = self.gauges()
        delivered = snap["delivered"] - previous.get("delivered", 0)
        latency = snap["latency_sum_s"] - previous.get("latency_sum_s", 0.0)
        rate = (snap["received"] - previous.get("received", 0)) / elapsed_s if elapsed_s > 0 else 0.0
        line = (f"stats received={snap['received']} delivered={snap['delivered']} acked={snap['acked']} "
                f"rate={rate:.1f}/s pending={gauges['pending_messages']} (max {gauges['pending_max']}) "
                f"oldest={gauges['oldest_pending_seconds']:.1f}s "
                f"latency_avg={1000 * latency / delivered if delivered else 0:.1f}ms "
                f"latency_max={1000 * snap['latency_max_s']:.0f}ms kafka_up={snap['kafka_up']} "
                f"stale={snap['stale_unacked']} parse_errors={snap['parse_errors'] or 0} "
                f"broker={snap['broker'] or '-'}")
        return line, snap
