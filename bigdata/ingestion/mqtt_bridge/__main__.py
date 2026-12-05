"""Chạy bridge MQTT ↔ Kafka: uplink (cảm biến, trạng thái bơm, kết quả lệnh) và downlink lệnh bơm.

    python -m mqtt_bridge            # cấu hình qua biến môi trường (xem README)

Mã thoát: 0 khi dừng bằng SIGINT/SIGTERM; 1 khi gặp lỗi không phục hồi được (tin chưa ACK
vẫn nằm trên broker và được gửi lại ở lần chạy sau); 2 khi topic Kafka chưa được tạo.
"""
import logging
import os
import signal
import sys
import threading
import time

from .config import from_env
from .downlink import DownlinkBridge
from .metrics import render_prometheus, start_http_server
from .uplink import UplinkBridge

DRAIN_TIMEOUT_S = 10.0


def main() -> int:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("mqtt_bridge")
    config = from_env()
    log.info("bridge %s: MQTT %s:%d %s → Kafka %s %s (receive_maximum=%d, ingest_channel=%s)",
             config.client_id, config.mqtt_host, config.mqtt_port, config.subscriptions,
             config.kafka_bootstrap, config.kafka_topics, config.receive_maximum, config.ingest_channel)

    # Import muộn để unit test không cần các thư viện này.
    from confluent_kafka import Consumer, KafkaException, Producer

    from .mqtt_client import create_client

    holder = {}
    producer_conf = config.producer_config()
    producer_conf["error_cb"] = lambda err: holder["bridge"].on_kafka_error(err)
    producer_conf["logger"] = logging.getLogger("librdkafka")
    producer = Producer(producer_conf)
    bridge = holder["bridge"] = UplinkBridge(config, producer)

    try:
        for name in config.kafka_topics:
            topic = producer.list_topics(name, timeout=10).topics.get(name)
            if topic is None or topic.error is not None:
                log.critical("Topic Kafka '%s' không dùng được (%s). Tạo topic bằng kafka_init "
                             "(infra/kafka/create-topics.sh) rồi chạy lại.", name,
                             topic.error if topic else "không có")
                return 2
    except KafkaException as exc:
        log.warning("Chưa kết nối được Kafka (%s); vẫn chạy: tin được giữ, chưa ACK cho tới khi Kafka lên", exc)

    client = create_client(config, bridge)
    bridge.attach(client.ack)

    downlink = None
    if config.downlink:
        consumer = Consumer({**config.consumer_config(), "logger": logging.getLogger("librdkafka.downlink")})
        consumer.subscribe([config.kafka_command_topic])
        downlink = DownlinkBridge(consumer, lambda topic, payload: client.publish(topic, payload, qos=1, retain=False),
                                  lambda: bool(bridge.metrics.snapshot()["mqtt_connected"]))
        log.info("downlink: Kafka '%s' (group %s) → MQTT greenhouse/{gh}/{zone}/cmd/pump",
                 config.kafka_command_topic, config.downlink_group)

    def gauges():
        return {**bridge.gauges(), **(downlink.gauges() if downlink else {})}

    if config.metrics_port:
        start_http_server(config.metrics_port,
                          lambda: render_prometheus(bridge.metrics.snapshot(), gauges()),
                          bridge.health)

    client.loop_start()

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    previous = bridge.metrics.snapshot()
    last_stats = time.monotonic()
    while not stop.is_set() and bridge.fatal is None:
        bridge.pump(0.1)
        if downlink is not None:
            downlink.step()
        now = time.monotonic()
        if now - last_stats >= config.stats_interval_s:
            line, previous = bridge.stats_line(previous, now - last_stats)
            if downlink is not None:
                line += " downlink=" + ",".join(f"{k[18:]}:{v}" for k, v in downlink.gauges().items())
            log.info("%s", line)
            last_stats = now

    if bridge.fatal is not None:
        bridge.pump(0)  # ACK nốt phần đã vào Kafka để giảm số tin bị gửi lại
        client.disconnect()
        client.loop_stop()
        log.critical("Dừng vì lỗi: %s. Tin chưa ACK vẫn nằm trên broker và sẽ được gửi lại.", bridge.fatal)
        return 1

    remaining = bridge.drain(DRAIN_TIMEOUT_S)
    if downlink is not None:
        downlink.consumer.close()  # lệnh chưa PUBACK chưa được commit: lần sau gửi lại
    client.disconnect()
    client.loop_stop()
    line, _ = bridge.stats_line(previous, time.monotonic() - last_stats)
    log.info("Đã dừng (%d record chưa được Kafka xác nhận, broker sẽ gửi lại). %s", remaining, line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
