"""Schema Spark cho Kafka record (raw_envelope.v1) và payload cảm biến (sensor_event.v1).

Field theo packages/contracts/schemas/raw_envelope.v1.schema.json và sensor_event.v1.schema.json.
"""
from pyspark.sql.types import (ArrayType, BooleanType, DoubleType, IntegerType, LongType, StringType, StructField,
                               StructType)

ENVELOPE_SCHEMA = StructType([
    StructField("envelope_version", IntegerType()),
    StructField("ingest_time", StringType()),
    StructField("ingest_channel", StringType()),
    StructField("bridge_id", StringType()),
    StructField("mqtt_topic", StringType()),
    StructField("mqtt_qos", IntegerType()),
    StructField("mqtt_retain", BooleanType()),
    StructField("mqtt_dup", BooleanType()),
    StructField("key", StringType()),
    StructField("key_source", StringType()),
    StructField("parse_error", StringType()),
    StructField("payload_encoding", StringType()),
    StructField("payload_bytes", LongType()),
    StructField("payload_truncated", BooleanType()),
    StructField("payload", StringType()),
    StructField("payload_sha256", StringType()),
])

SENSOR_EVENT_SCHEMA = StructType([
    StructField("schema_version", IntegerType()),
    StructField("message_id", StringType()),
    StructField("device_id", StringType()),
    StructField("greenhouse_id", StringType()),
    StructField("zone_id", StringType()),
    StructField("scope", StringType()),
    StructField("sensor_type", StringType()),
    StructField("value", DoubleType()),
    StructField("unit", StringType()),
    StructField("event_time", StringType()),
    StructField("seq", LongType()),
    StructField("boot_id", StringType()),
    StructField("dataset_id", StringType()),
    StructField("battery", IntegerType()),
    StructField("rssi", IntegerType()),
    StructField("fw", StringType()),
    StructField("source", StringType()),
])

CATALOG_SCHEMA = StructType([
    StructField("sensor_type", StringType(), False),
    StructField("unit", StringType(), False),
    StructField("scope", StringType(), False),
    StructField("valid_min", DoubleType()),
    StructField("valid_max", DoubleType()),
    StructField("rule_type", StringType(), False),
    StructField("normal_min", DoubleType()),
    StructField("normal_max", DoubleType()),
    StructField("critical_below", DoubleType()),
    StructField("critical_above", DoubleType()),
    StructField("active_start", StringType()),
    StructField("active_end", StringType()),
    StructField("outside_active_status", StringType()),
    StructField("topic_zone", StringType()),
])

PUMP_STATE_SCHEMA = StructType([
    StructField("command_id", StringType()),
    StructField("state", StringType()),
    StructField("event_time", StringType()),
    StructField("boot_id", StringType()),
    StructField("seq", LongType()),
])

# Sự kiện cảnh báo (alert.v1) ra từ applyInPandasWithState của Q4.
ALERT_EVENT_SCHEMA = StructType([
    StructField("schema_version", IntegerType()),
    StructField("alert_id", StringType()),
    StructField("transition", StringType()),
    StructField("greenhouse_id", StringType()),
    StructField("zone_id", StringType()),
    StructField("device_id", StringType()),
    StructField("sensor_type", StringType()),
    StructField("rule", StringType()),
    StructField("severity", StringType()),
    StructField("value", DoubleType()),
    StructField("threshold", DoubleType()),
    StructField("message", StringType()),
    StructField("started_at", StringType()),
    StructField("event_time", StringType()),
    StructField("resolved", BooleanType()),
    StructField("resolved_at", StringType()),
])

ALERT_STATE_SCHEMA = StructType([StructField("json", StringType())])

# ground_truth.v1 (packages/contracts/schemas/ground_truth.v1.schema.json) cho Q6. `details` là object tùy loại lỗi:
# khai báo StringType để Spark giữ nguyên văn JSON của object đó.
GROUND_TRUTH_SCHEMA = StructType([
    StructField("schema_version", IntegerType()),
    StructField("run_id", StringType()),
    StructField("boot_id", StringType()),
    StructField("fault_id", StringType()),
    StructField("fault", StringType()),
    StructField("phase", StringType()),
    StructField("trigger", StringType()),
    StructField("greenhouse_id", StringType()),
    StructField("zone_id", StringType()),
    StructField("sensor_type", StringType()),
    StructField("device_ids", ArrayType(StringType())),
    StructField("message_ids", ArrayType(StringType())),
    StructField("start", StringType()),
    StructField("end", StringType()),
    StructField("expected", ArrayType(StringType())),
    StructField("details", StringType()),
    StructField("emitted_at", StringType()),
])

# Hợp các field của pump_command.v1, pump_command_result.v1 và pump_state.v1: Q6 parse cả ba topic bằng một schema.
IRRIGATION_PAYLOAD_SCHEMA = StructType([
    StructField("command_id", StringType()),
    StructField("greenhouse_id", StringType()),
    StructField("zone_id", StringType()),
    StructField("action", StringType()),
    StructField("duration_s", IntegerType()),
    StructField("issued_at", StringType()),
    StructField("expires_at", StringType()),
    StructField("actor", StringType()),
    StructField("correlation_id", StringType()),
    StructField("state", StringType()),
    StructField("result", StringType()),
    StructField("reason", StringType()),
    StructField("event_time", StringType()),
    StructField("boot_id", StringType()),
    StructField("seq", LongType()),
])
