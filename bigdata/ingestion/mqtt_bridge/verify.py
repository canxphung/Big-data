"""Đối chiếu MQTT ↔ Kafka: mọi tin broker đã nhận trong cửa sổ đo phải có trong Kafka.

    python -m mqtt_bridge.verify --duration 120

1. Ghi lại high watermark hiện tại của từng partition Kafka.
2. Một subscriber MQTT độc lập (clean session) ghi định danh mọi tin cảm biến trong `--duration` giây.
   Định danh = `message_id` nếu payload là JSON có field này, nếu không thì sha256 của payload,
   nên cả tin hỏng cũng được đối chiếu.
3. Đọc Kafka từ watermark ở bước 1 tới khi thấy đủ hoặc `--idle-timeout` giây không khớp thêm định danh nào
   (cho bridge thời gian xả backlog sau khi Kafka/bridge vừa bị tắt).

Trong lúc chạy có thể tắt bridge hoặc Kafka để kiểm tra không mất tin. Thoát 0 nếu không thiếu tin.
Cần paho-mqtt và confluent-kafka (có sẵn trong image bridge).
"""
import argparse
import hashlib
import json
import statistics
import sys
import threading
import time
import uuid
from collections import Counter
from datetime import datetime

from .envelope import decode_payload

DUPLICATE_GRACE_S = 5.0


def identity(payload: bytes) -> str:
    try:
        obj = json.loads(payload)
        if isinstance(obj, dict) and isinstance(obj.get("message_id"), str):
            return obj["message_id"]
    except (ValueError, RecursionError):
        pass
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def main() -> int:
    import os

    import paho.mqtt.client as mqtt
    from confluent_kafka import Consumer, TopicPartition

    parser = argparse.ArgumentParser(prog="mqtt_bridge.verify", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--duration", type=float, default=60, help="số giây quan sát MQTT")
    parser.add_argument("--idle-timeout", type=float, default=60,
                        help="dừng đọc Kafka sau N giây không khớp thêm định danh nào")
    parser.add_argument("--mqtt-topic", default=os.getenv("BRIDGE_MQTT_TOPIC", "greenhouse/+/+/sensor/+"))
    parser.add_argument("--kafka-topic", default=os.getenv("BRIDGE_KAFKA_TOPIC", "iot.sensor.raw"))
    args = parser.parse_args()

    host, port = os.getenv("MQTT_HOST", "localhost"), int(os.getenv("MQTT_PORT", "1883"))

    def new_consumer():
        return Consumer({
            "bootstrap.servers": os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9094"),
            "group.id": f"verify-{uuid.uuid4()}",
            "enable.auto.commit": False,
            "enable.partition.eof": False,
        })

    # Consumer chỉ mở lúc lấy watermark và lúc đọc lại, để không spam log nếu Kafka bị tắt khi quan sát.
    consumer = new_consumer()
    partitions = consumer.list_topics(args.kafka_topic, timeout=10).topics[args.kafka_topic].partitions
    start = [TopicPartition(args.kafka_topic, p, consumer.get_watermark_offsets(
        TopicPartition(args.kafka_topic, p), timeout=10)[1]) for p in sorted(partitions)]
    consumer.close()

    observed: Counter = Counter()
    lock = threading.Lock()

    def on_message(_c, _u, message):
        with lock:
            observed[identity(message.payload)] += 1

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"verify-{uuid.uuid4().hex[:12]}",
                         clean_session=True)
    client.on_connect = lambda c, *_: c.subscribe(args.mqtt_topic, qos=1)
    client.on_message = on_message
    if os.getenv("MQTT_USERNAME"):
        client.username_pw_set(os.getenv("MQTT_USERNAME"), os.getenv("MQTT_PASSWORD"))
    client.connect(host, port, keepalive=30)
    client.loop_start()
    print(f"Quan sát MQTT '{args.mqtt_topic}' trong {args.duration:.0f}s ...", flush=True)
    time.sleep(args.duration)
    client.disconnect()
    client.loop_stop()
    with lock:
        expected = set(observed)
    print(f"MQTT: {sum(observed.values())} tin, {len(expected)} định danh. Đọc Kafka '{args.kafka_topic}' ...",
          flush=True)

    consumer = new_consumer()
    consumer.assign(start)
    seen: Counter = Counter()
    parse_errors: Counter = Counter()
    lag_ms = []
    records = 0
    # Simulator vẫn gửi tiếp nên luôn có record mới; "idle" tính theo định danh mới khớp được.
    last_progress = time.monotonic()
    complete_at = None
    while True:
        now = time.monotonic()
        if complete_at is not None and now - complete_at >= DUPLICATE_GRACE_S:
            break
        if complete_at is None and now - last_progress >= args.idle_timeout:
            break
        msg = consumer.poll(0.5)
        if msg is None:
            continue
        if msg.error():
            print(f"Kafka error: {msg.error()}", file=sys.stderr)
            continue
        records += 1
        doc = json.loads(msg.value())
        payload = decode_payload(doc)
        ident = identity(payload)
        if ident not in expected:
            continue
        if ident not in seen:
            last_progress = time.monotonic()
        seen[ident] += 1
        if complete_at is None and len(seen) == len(expected):
            complete_at = time.monotonic()  # đọc thêm một chút để đếm bản trùng
        if doc.get("parse_error"):
            parse_errors[doc["parse_error"]] += 1
        elif seen[ident] == 1:
            try:
                event_time = json.loads(payload).get("event_time")
                lag_ms.append((_parse_time(doc["ingest_time"]) - _parse_time(event_time)).total_seconds() * 1000)
            except (TypeError, ValueError, AttributeError):
                pass
    consumer.close()

    missing = expected - set(seen)
    duplicates = sum(count - 1 for count in seen.values() if count > 1)
    print(f"Kafka: đọc {records} record từ watermark lúc bắt đầu; khớp {len(seen)}/{len(expected)} định danh.")
    print(f"Thiếu: {len(missing)}  Trùng (at-least-once): {duplicates}  Payload không parse được: "
          f"{dict(parse_errors) or 0}")
    if lag_ms:
        lag_ms.sort()
        print(f"Độ trễ thiết bị → bridge (ingest_time − event_time): p50={statistics.median(lag_ms):.0f}ms "
              f"p99={lag_ms[int(0.99 * (len(lag_ms) - 1))]:.0f}ms max={lag_ms[-1]:.0f}ms")
    if missing:
        print("Ví dụ định danh thiếu:", ", ".join(sorted(missing)[:10]))
        return 1
    print("OK: không thiếu tin nào.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
