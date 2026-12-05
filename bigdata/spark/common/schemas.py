"""Schema Spark cho Kafka record (raw_envelope.v1) và payload cảm biến (sensor_event.v1).

Field theo docs/agents/proposals/contract-v1.1/raw_envelope.v1.schema.json và
packages/contracts/schemas/sensor_event.v1.schema.json.
"""
from pyspark.sql.types import (BooleanType, DoubleType, IntegerType, LongType, StringType, StructField,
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
])
