"""Bộ đếm, log thống kê định kỳ và HTTP `/metrics` (Prometheus text) + `/healthz`.

Không dùng thư viện ngoài. Bộ đếm được cập nhật từ luồng MQTT lẫn luồng chính nên có khóa.
"""
import json
import logging
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, Optional

logger = logging.getLogger(__name__)

# Mosquitto công bố qua $SYS (toàn broker, không riêng bridge). Broker khác có thể không có.
SYS_TOPICS = {
    "$SYS/broker/publish/messages/dropped": "broker_dropped_messages",
    "$SYS/broker/store/messages/count": "broker_stored_messages",
}


class Metrics:
    def __init__(self):
        self._lock = threading.Lock()
        self.received = 0
        self.delivered = 0
        self.delivery_failures = 0
        self.acked = 0
        self.stale_unacked = 0
        self.connects = 0
        self.session_lost = 0
        self.parse_errors: Counter = Counter()
        self.latency_sum_s = 0.0
        self.latency_max_s = 0.0
        self.mqtt_connected = False
        self.kafka_up: Optional[bool] = None
        self.broker: Dict[str, float] = {}

    def on_received(self, parse_error: Optional[str]) -> None:
        with self._lock:
            self.received += 1
            if parse_error:
                self.parse_errors[parse_error] += 1

    def on_delivered(self, latency_s: float) -> None:
        with self._lock:
            self.delivered += 1
            self.latency_sum_s += latency_s
            if latency_s > self.latency_max_s:
                self.latency_max_s = latency_s
            self.kafka_up = True

    def on_delivery_failed(self) -> None:
        with self._lock:
            self.delivery_failures += 1

    def on_released(self, acked: int, stale: int) -> None:
        if acked or stale:
            with self._lock:
                self.acked += acked
                self.stale_unacked += stale

    def on_connected(self, session_present: bool, first: bool) -> None:
        with self._lock:
            self.mqtt_connected = True
            self.connects += 1
            if not session_present and not first:
                self.session_lost += 1

    def on_disconnected(self) -> None:
        with self._lock:
            self.mqtt_connected = False

    def set_kafka_up(self, up: bool) -> None:
        with self._lock:
            self.kafka_up = up

    def on_sys(self, topic: str, payload: bytes) -> None:
        name = SYS_TOPICS.get(topic)
        if not name:
            return
        try:
            value = float(payload.decode("ascii").strip())
        except (UnicodeDecodeError, ValueError):
            return
        with self._lock:
            self.broker[name] = value

    def snapshot(self) -> Dict[str, object]:
        with self._lock:
            return {
                "received": self.received,
                "delivered": self.delivered,
                "delivery_failures": self.delivery_failures,
                "acked": self.acked,
                "stale_unacked": self.stale_unacked,
                "connects": self.connects,
                "session_lost": self.session_lost,
                "parse_errors": dict(self.parse_errors),
                "latency_sum_s": self.latency_sum_s,
                "latency_max_s": self.latency_max_s,
                "mqtt_connected": self.mqtt_connected,
                "kafka_up": self.kafka_up,
                "broker": dict(self.broker),
            }


def render_prometheus(snap: Dict[str, object], gauges: Dict[str, float]) -> str:
    lines = []

    def metric(name: str, kind: str, value, help_text: str, labels: str = "") -> None:
        if not any(line.startswith(f"# TYPE bridge_{name} ") for line in lines):
            lines.append(f"# HELP bridge_{name} {help_text}")
            lines.append(f"# TYPE bridge_{name} {kind}")
        lines.append(f"bridge_{name}{labels} {value}")

    metric("mqtt_messages_received_total", "counter", snap["received"], "Bản tin MQTT đã nhận")
    metric("kafka_messages_delivered_total", "counter", snap["delivered"], "Record Kafka đã được broker xác nhận")
    metric("kafka_delivery_failures_total", "counter", snap["delivery_failures"], "Lỗi giao Kafka vĩnh viễn")
    metric("mqtt_acks_sent_total", "counter", snap["acked"], "PUBACK đã gửi sau khi Kafka xác nhận")
    metric("mqtt_stale_unacked_total", "counter", snap["stale_unacked"],
           "Tin của kết nối cũ không ACK, broker sẽ gửi lại")
    metric("mqtt_connects_total", "counter", snap["connects"], "Số lần kết nối MQTT thành công")
    metric("mqtt_session_lost_total", "counter", snap["session_lost"],
           "Nối lại nhưng broker không còn session (có thể mất tin)")
    for reason, count in sorted(snap["parse_errors"].items()):
        metric("parse_errors_total", "counter", count, "Payload chuyển nguyên trạng nhưng không parse được",
               f'{{reason="{reason}"}}')
    metric("delivery_latency_seconds_sum", "counter", round(snap["latency_sum_s"], 6),
           "Tổng thời gian từ lúc nhận MQTT tới Kafka xác nhận")
    metric("delivery_latency_seconds_count", "counter", snap["delivered"], "Số mẫu độ trễ")
    metric("mqtt_connected", "gauge", int(bool(snap["mqtt_connected"])), "1 nếu đang kết nối MQTT")
    if snap["kafka_up"] is not None:
        metric("kafka_up", "gauge", int(bool(snap["kafka_up"])), "0 khi librdkafka báo mọi broker ngừng")
    for name, value in gauges.items():
        metric(name, "gauge", value, name.replace("_", " "))
    for name, value in sorted(snap["broker"].items()):
        metric(name, "gauge", value, "Giá trị $SYS của Mosquitto (toàn broker)")
    return "\n".join(lines) + "\n"


def start_http_server(port: int, metrics_text: Callable[[], str],
                      health: Callable[[], Dict[str, object]]) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (tên do http.server quy định)
            if self.path == "/metrics":
                body, status, ctype = metrics_text().encode(), 200, "text/plain; version=0.0.4; charset=utf-8"
            elif self.path == "/healthz":
                info = health()
                body = json.dumps(info).encode()
                status, ctype = (200 if info.get("status") == "ok" else 503), "application/json"
            else:
                body, status, ctype = b"not found\n", 404, "text/plain"
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):  # healthcheck mỗi vài giây, không ghi log
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="metrics-http", daemon=True).start()
    logger.info("Metrics/health trên :%d (/metrics, /healthz)", port)
    return server
