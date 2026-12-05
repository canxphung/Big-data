#!/bin/sh
# Tạo Kafka topics theo bảng "Kafka topics" ở docs/design/bigdata-design.md mục 5.
# Idempotent: chạy lại không xóa hay đổi topic đã có. Lỗi thì exit != 0 để compose báo rõ.
set -eu

BOOTSTRAP="${KAFKA_BOOTSTRAP_SERVERS:-kafka:9092}"
RF="${KAFKA_REPLICATION_FACTOR:-1}"
TOPICS_BIN=/opt/kafka/bin/kafka-topics.sh

DAY_MS=86400000

create() {
  name="$1"
  partitions="$2"
  shift 2
  "$TOPICS_BIN" --bootstrap-server "$BOOTSTRAP" --create --if-not-exists \
    --topic "$name" --partitions "$partitions" --replication-factor "$RF" "$@"
}

create iot.sensor.raw         6 --config retention.ms=$((7 * DAY_MS))
create iot.sensor.deadletter  1 --config retention.ms=$((14 * DAY_MS))
create iot.alerts             3 --config retention.ms=$((7 * DAY_MS))
create iot.actuator.commands  3 --config retention.ms=$((1 * DAY_MS))
create iot.actuator.state     3 --config cleanup.policy=compact
create iot.actuator.results   3 --config retention.ms=$((7 * DAY_MS))  # pump_command_result.v1 (ADR-0002)
create iot.irrigation.events  1 --config retention.ms=$((30 * DAY_MS))
create iot.sim.ground_truth   1 --config retention.ms=$((30 * DAY_MS))

echo "Kafka topics on $BOOTSTRAP:"
"$TOPICS_BIN" --bootstrap-server "$BOOTSTRAP" --list
