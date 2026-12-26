"""Transform dùng chung: Kafka record → bản ghi cảm biến đã kiểm tra; chọn bản mới nhất mỗi khóa.

`parse_readings` giữ mọi record (kể cả hỏng) và gắn `quality`/`error_reason`, để Q1 bronze/DLQ dùng
lại được. Quy tắc trạng thái theo packages/contracts/build_catalog.py: critical (cận loại trừ) →
warning (ngoài khoảng normal, biên tính là normal) → normal.

Yêu cầu `spark.sql.session.timeZone=UTC`: event_time được chuẩn hóa và đổi giờ địa phương dựa trên đó.
"""
from typing import Optional

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F

from .catalog import CATALOG_COLUMNS, catalog_rows, load_catalog
from .schemas import (CATALOG_SCHEMA, ENVELOPE_SCHEMA, GROUND_TRUTH_SCHEMA, IRRIGATION_PAYLOAD_SCHEMA,
                      SENSOR_EVENT_SCHEMA)

# Định dạng cố định độ rộng: so sánh chuỗi cũng là so sánh thời gian (Redis Lua dựa vào điều này).
EVENT_TIME_FORMAT = "yyyy-MM-dd'T'HH:mm:ss.SSS'Z'"
TZ_SUFFIX = r"(Z|[+-][0-9]{2}:[0-9]{2})$"
REQUIRED_TEXT = ("message_id", "device_id", "greenhouse_id", "scope", "sensor_type", "unit", "event_time",
                 "boot_id")

# Mã lỗi, theo thứ tự kiểm tra (record chỉ mang lỗi đầu tiên gặp phải).
ERROR_REASONS = ("invalid_envelope", "invalid_json", "not_object", "invalid_utf8", "payload_too_large",
                 "invalid_schema", "unsupported_schema_version", "unknown_sensor_type", "scope_mismatch",
                 "identity_mismatch", "unit_mismatch", "out_of_range", "naive_timestamp", "invalid_timestamp", "future_event")

# Định danh một bản tin (lake.json: silver `row_identity`). `message_id` do thiết bị đặt, có thể chỉ là số đếm, nên hai
# thiết bị hoặc hai lần khởi động được phép trùng nhau; gửi lại (retry) giữ nguyên cả ba trường.
EVENT_IDENTITY = ("device_id", "boot_id", "message_id")

# Cột của iot.sensor_readings, đúng thứ tự trong packages/contracts/cql/schema.cql (Q2).
SENSOR_READINGS_COLUMNS = ("greenhouse_id", "zone_id", "sensor_type", "day", "event_time", "message_id", "device_id",
                           "scope", "value", "unit", "status", "quality", "seq", "boot_id", "source", "ingest_time")

# Cột của iot.sensor_agg_1m, đúng thứ tự trong packages/contracts/cql/schema.cql (Q3).
SENSOR_AGG_1M_COLUMNS = ("greenhouse_id", "sensor_type", "day", "window_start", "zone_id", "window_end", "avg_value",
                         "min_value", "max_value", "stddev_value", "count", "is_final")

# Cột của iot.alerts, đúng thứ tự trong packages/contracts/cql/schema.cql (Q4).
ALERTS_COLUMNS = ("greenhouse_id", "day", "event_time", "alert_id", "zone_id", "device_id", "sensor_type", "rule",
                  "severity", "value", "threshold", "message", "resolved", "resolved_at")

# Trường của sự kiện cảnh báo (packages/contracts/schemas/alert.v1.schema.json), thứ tự cố định.
ALERT_EVENT_FIELDS = ("schema_version", "alert_id", "transition", "greenhouse_id", "zone_id", "device_id", "sensor_type",
                      "rule", "severity", "value", "threshold", "message", "started_at", "event_time", "resolved",
                      "resolved_at")

# Cột của bản ghi latest ghi ra serving layer.
LATEST_FIELDS = ("greenhouse_id", "zone_id", "scope", "sensor_type", "value", "unit", "event_time", "seq",
                 "boot_id", "source", "message_id", "status", "quality")


def catalog_frame(spark: SparkSession, catalog: dict) -> DataFrame:
    """Catalog thành DataFrame dựng trong JVM (literal), không qua worker Python như createDataFrame từ list: job
    batch không phải giữ thêm một tiến trình Python ~150 MB chỉ vì bảng 10 dòng này. Cùng cột, kiểu theo
    CATALOG_SCHEMA."""
    types = {f.name: f.dataType for f in CATALOG_SCHEMA.fields}
    rows = [F.struct(*[F.lit(row[c]).cast(types[c]).alias(c) for c in CATALOG_COLUMNS])
            for row in catalog_rows(catalog)]
    return spark.range(1).select(F.inline(F.array(*rows)))


def _blank(col: Column) -> Column:
    return col.isNull() | (F.length(col) == 0)


def _require_utc(df: DataFrame) -> None:
    tz = df.sparkSession.conf.get("spark.sql.session.timeZone")
    if tz not in ("UTC", "Etc/UTC", "Z", "+00:00"):
        raise ValueError(f"spark.sql.session.timeZone phải là UTC (đang là {tz})")


def _future_event(max_future_s: int) -> Column:
    """event_time sau lúc bridge nhận (`ingest_time`) quá `max_future_s`. So với ingest_time chứ không với giờ chạy,
    nên đọc lại cùng record (đọc bù backlog, bronze, batch) cho cùng kết quả; envelope thiếu ingest_time thì so với
    giờ chạy."""
    reference = F.coalesce(F.to_timestamp("ingest_time"), F.current_timestamp())
    return F.col("event_ts") > reference + F.expr(f"INTERVAL {int(max_future_s)} SECONDS")


def _validate(raw: DataFrame, catalog: DataFrame, greenhouse_tz: str, max_future_s: int,
              keep: tuple = ()) -> DataFrame:
    """Parse envelope + payload, kiểm tra theo catalog. Trả mọi cột trung gian: struct envelope `e`, field payload
    (`event_time` còn là chuỗi gốc), `event_ts`, cột catalog `c_*`, `error_reason`, `status`, cùng các cột `keep` của
    `raw` (tên không được trùng field payload)."""
    _require_utc(raw)
    envelope = F.from_json(F.col("value").cast("string"), ENVELOPE_SCHEMA)
    df = (raw.select(*keep, envelope.alias("e"))
          .select(*keep, "e",
                  F.col("e.envelope_version").alias("envelope_version"),
                  F.col("e.parse_error").alias("parse_error"),
                  F.col("e.ingest_time").alias("ingest_time"),
                  F.when(F.col("e.payload_encoding") == "text",
                         F.from_json(F.col("e.payload"), SENSOR_EVENT_SCHEMA)).alias("p"))
          .select(*keep, "e", "envelope_version", "parse_error", "ingest_time", "p.*"))

    cat = F.broadcast(catalog.select([F.col(c).alias(f"c_{c}") for c in CATALOG_COLUMNS]))
    df = df.join(cat, df["sensor_type"] == cat["c_sensor_type"], "left")
    df = df.withColumn("event_ts", F.to_timestamp("event_time"))

    value = F.col("value")
    missing = F.col("schema_version").isNull() | value.isNull() | F.col("seq").isNull()
    for name in REQUIRED_TEXT:
        missing = missing | _blank(F.col(name))
    scope_bad = ((F.col("scope") != F.col("c_scope"))
                 | ((F.col("c_scope") == "greenhouse") & F.col("zone_id").isNotNull())
                 | ((F.col("c_scope") == "zone") & _blank(F.col("zone_id"))))
    # Thiết bị chỉ được khai đúng mình: device_id là {gh}-{zone}-{sensor} (scope nhà kính: {gh}-{sensor}) và bản tin phải
    # tới từ topic của chính nó. Replay/backfill ghi thẳng Kafka không có topic (null) thì chỉ kiểm tra device_id.
    topic = F.col("e.mqtt_topic")
    identity_bad = ((F.col("device_id") != F.concat_ws("-", "greenhouse_id", "zone_id", "sensor_type"))
                    | (topic.isNotNull()
                       & (topic != F.concat_ws("/", F.lit("greenhouse"), "greenhouse_id",
                                               F.coalesce("zone_id", "c_topic_zone"), F.lit("sensor"), "sensor_type"))))
    out_of_range = F.isnan(value) | (value < F.col("c_valid_min")) | (value > F.col("c_valid_max"))
    future = _future_event(max_future_s)

    reason = (F.when(F.col("envelope_version").isNull(), F.lit("invalid_envelope"))
              .when(F.col("parse_error").isNotNull(), F.col("parse_error"))
              .when(missing, F.lit("invalid_schema"))
              .when(F.col("schema_version") != 1, F.lit("unsupported_schema_version"))
              .when(F.col("c_sensor_type").isNull(), F.lit("unknown_sensor_type"))
              .when(scope_bad, F.lit("scope_mismatch"))
              .when(identity_bad, F.lit("identity_mismatch"))
              .when(F.col("unit") != F.col("c_unit"), F.lit("unit_mismatch"))
              .when(out_of_range, F.lit("out_of_range"))
              .when(~F.col("event_time").rlike(TZ_SUFFIX), F.lit("naive_timestamp"))
              .when(F.col("event_ts").isNull(), F.lit("invalid_timestamp"))
              .when(future, F.lit("future_event")))
    df = df.withColumn("error_reason", reason)

    local_hm = F.date_format(F.from_utc_timestamp(F.col("event_ts"), greenhouse_tz), "HH:mm")
    outside_active = (F.col("c_active_start").isNotNull()
                      & ~((local_hm >= F.col("c_active_start")) & (local_hm < F.col("c_active_end"))))
    critical = ((F.col("c_critical_below").isNotNull() & (value < F.col("c_critical_below")))
                | (F.col("c_critical_above").isNotNull() & (value > F.col("c_critical_above"))))
    warning = ((F.col("c_normal_min").isNotNull() & (value < F.col("c_normal_min")))
               | (F.col("c_normal_max").isNotNull() & (value > F.col("c_normal_max"))))
    status = (F.when(F.col("error_reason").isNotNull(), F.lit(None).cast("string"))
              # water_flow cần trạng thái bơm cùng thời điểm (pump_state_cross_rule): chưa có trong luồng này.
              .when(F.col("c_rule_type") != "static", F.lit("unknown"))
              .when(outside_active, F.coalesce(F.col("c_outside_active_status"), F.lit("normal")))
              .when(critical, F.lit("critical"))
              .when(warning, F.lit("warning"))
              .otherwise(F.lit("normal")))
    return df.withColumn("status", status)


def parse_readings(raw: DataFrame, catalog: DataFrame, greenhouse_tz: str, max_future_s: int = 60) -> DataFrame:
    """`raw` có cột `value` (binary/string) là Kafka record value theo raw_envelope.v1.

    Mỗi record ra đúng một dòng: `quality` = valid|invalid, `error_reason` (null khi valid),
    `status` (null khi invalid), `event_time` chuẩn hóa UTC và `event_ts` dạng timestamp.
    """
    df = _validate(raw, catalog, greenhouse_tz, max_future_s)
    return df.select(
        "greenhouse_id", "zone_id", "scope", "sensor_type", "device_id", "message_id", "value", "unit",
        F.date_format("event_ts", EVENT_TIME_FORMAT).alias("event_time"), "event_ts", "seq", "boot_id",
        F.coalesce(F.col("source"), F.lit("device")).alias("source"), "ingest_time",
        F.when(F.col("error_reason").isNull(), F.lit("valid")).otherwise(F.lit("invalid")).alias("quality"),
        "status", "error_reason",
    )


# --- Q1: bronze --------------------------------------------------------------------------------

# Cột của bronze/sensor_readings, đúng thứ tự trong packages/contracts/lake.json; hai cột cuối là partition.
BRONZE_COLUMNS = ("kafka_topic", "kafka_partition", "kafka_offset", "kafka_timestamp", "kafka_key", "raw_value",
                  "envelope_version", "ingest_time", "ingest_channel", "bridge_id", "mqtt_topic", "parse_error",
                  "payload_encoding", "payload_truncated", "schema_version", "message_id", "device_id",
                  "greenhouse_id", "zone_id", "scope", "value", "unit", "event_time", "seq", "boot_id", "source",
                  "dataset_id", "quality", "status", "error_reason", "processed_at", "date", "sensor_type")
BRONZE_PARTITIONS = ("date", "sensor_type")
UNKNOWN_SENSOR_TYPE = "_unknown"
KAFKA_SOURCE_SCHEMA = ("key binary, value binary, topic string, partition int, offset long, timestamp timestamp, "
                       "timestampType int")


def bronze_schema(spark: SparkSession, catalog: Optional[dict] = None):
    """Schema của bronze/sensor_readings (thứ tự `BRONZE_COLUMNS`), dựng từ `bronze_rows` trên một khung Kafka rỗng.

    Đọc bronze phải dùng schema này, không để Spark suy schema từ footer: retention xóa thư mục `date=` cũ trong khi
    `_spark_metadata` của file sink vẫn liệt kê file của chúng, mà Spark suy schema bằng footer của file đầu danh sách
    (thường là file cũ nhất đã bị xóa). Có schema rồi, lọc theo `date` thì Spark bỏ qua partition đã xóa."""
    doc = catalog or load_catalog()
    empty = spark.createDataFrame([], KAFKA_SOURCE_SCHEMA)
    return bronze_rows(empty, catalog_frame(spark, doc), doc["topology"]["timezone"]).select(*BRONZE_COLUMNS).schema


def bronze_rows(kafka: DataFrame, catalog: DataFrame, greenhouse_tz: str, max_future_s: int = 60) -> DataFrame:
    """Kafka record (cột nguồn Kafka: key, value, topic, partition, offset, timestamp) → dòng bronze (Q1).

    Mỗi record ra đúng một dòng, không lọc, không loại trùng: bronze giữ cả JSON hỏng, invalid, trùng, trễ. Kiểm
    tra cùng luật với Q2–Q5 (`_validate`) nên `quality`/`error_reason` khớp các tầng sau. `raw_value` là nguyên byte
    của record. Partition không phụ thuộc giờ chạy, nên đọc lại cùng offset cho cùng partition:

    - `date`: ngày UTC của event_time nếu đọc được, có timezone và không phải `future_event`; ngược lại ngày của
      ingest_time, rồi của Kafka timestamp (envelope hỏng). `event_time` không dùng được thì để null.
    - `sensor_type`: loại có trong catalog, ngược lại `_unknown` (giá trị lạ không tạo partition mới).
    """
    src = kafka.select(F.col("value"),
                       F.col("topic").alias("kafka_topic"), F.col("partition").alias("kafka_partition"),
                       F.col("offset").alias("kafka_offset"), F.col("timestamp").alias("kafka_timestamp"),
                       F.col("key").cast("string").alias("kafka_key"), F.col("value").alias("raw_value"))
    keep = ("kafka_topic", "kafka_partition", "kafka_offset", "kafka_timestamp", "kafka_key", "raw_value")
    df = _validate(src, catalog, greenhouse_tz, max_future_s, keep=keep)

    ingest_ts = F.to_timestamp("ingest_time")
    usable_event = F.col("event_ts").isNotNull() & F.col("event_time").rlike(TZ_SUFFIX) & ~_future_event(max_future_s)
    event_ts = F.when(usable_event, F.col("event_ts"))
    return df.select(
        *keep,
        "envelope_version", ingest_ts.alias("ingest_time"), F.col("e.ingest_channel").alias("ingest_channel"),
        F.col("e.bridge_id").alias("bridge_id"), F.col("e.mqtt_topic").alias("mqtt_topic"), "parse_error",
        F.col("e.payload_encoding").alias("payload_encoding"), F.col("e.payload_truncated").alias("payload_truncated"),
        "schema_version", "message_id", "device_id", "greenhouse_id", "zone_id", "scope", "value", "unit",
        event_ts.alias("event_time"), "seq", "boot_id", "source", "dataset_id",
        F.when(F.col("error_reason").isNull(), F.lit("valid")).otherwise(F.lit("invalid")).alias("quality"),
        "status", "error_reason",
        F.current_timestamp().alias("processed_at"),
        F.to_date(F.coalesce(event_ts, ingest_ts, F.col("kafka_timestamp"))).alias("date"),
        F.coalesce(F.col("c_sensor_type"), F.lit(UNKNOWN_SENSOR_TYPE)).alias("sensor_type"),
    )


# --- Q6: archive ground truth và lịch sử tưới ------------------------------------------------------

_PROVENANCE = ("kafka_topic", "kafka_partition", "kafka_offset", "kafka_timestamp", "kafka_key", "raw_value")

# Cột của bronze/ground_truth và bronze/irrigation_events, đúng thứ tự trong packages/contracts/lake.json.
GROUND_TRUTH_COLUMNS = _PROVENANCE + (
    "envelope_version", "ingest_time", "mqtt_topic", "parse_error", "schema_version", "run_id", "boot_id", "fault_id",
    "fault", "phase", "trigger", "greenhouse_id", "zone_id", "sensor_type", "device_ids", "message_ids", "start_time",
    "end_time", "expected", "details", "emitted_at", "quality", "error_reason", "processed_at", "date")
IRRIGATION_COLUMNS = _PROVENANCE + (
    "envelope_version", "ingest_time", "mqtt_topic", "parse_error", "greenhouse_id", "zone_id", "command_id", "action",
    "duration_s", "actor", "correlation_id", "issued_at", "expires_at", "state", "result", "reason", "boot_id", "seq",
    "event_time", "quality", "error_reason", "processed_at", "date", "kind")
IRRIGATION_PARTITIONS = ("date", "kind")
# Theo enum của ground_truth.v1.
GROUND_TRUTH_FAULTS = ("spike", "duplicate", "late", "malformed", "stuck", "dropout", "pump_fault", "leak")
GROUND_TRUTH_PHASES = ("instant", "start", "end")
ACTUATOR_TOPIC_RE = r"^greenhouse/(gh[0-9]{2})/(z[0-9]+)/actuator/pump/(state|result)$"


def _provenance(kafka: DataFrame) -> DataFrame:
    return kafka.select(F.col("value"),
                        F.col("topic").alias("kafka_topic"), F.col("partition").alias("kafka_partition"),
                        F.col("offset").alias("kafka_offset"), F.col("timestamp").alias("kafka_timestamp"),
                        F.col("key").cast("string").alias("kafka_key"), F.col("value").alias("raw_value"))


def _utc(col: Column) -> Column:
    """Chuỗi ISO-8601 có timezone → timestamp; thiếu timezone hoặc không đọc được → null."""
    return F.when(col.rlike(TZ_SUFFIX), F.to_timestamp(col))


def _quality(reason: Column) -> Column:
    return F.when(reason.isNull(), F.lit("valid")).otherwise(F.lit("invalid"))


def ground_truth_rows(kafka: DataFrame) -> DataFrame:
    """Kafka `iot.sim.ground_truth` (raw_envelope.v1 + ground_truth.v1) → dòng bronze/ground_truth (Q6).

    Mỗi record một dòng, kể cả hỏng: `raw_value` giữ nguyên byte nên nhãn không mất vì lỗi schema. `quality = invalid`
    khi envelope hỏng, bridge báo lỗi parse, hoặc thiếu field bắt buộc/sai enum.
    """
    e = F.from_json(F.col("value").cast("string"), ENVELOPE_SCHEMA)
    df = (_provenance(kafka).select(*_PROVENANCE, e.alias("e"))
          .withColumn("p", F.when(F.col("e.payload_encoding") == "text",
                                  F.from_json(F.col("e.payload"), GROUND_TRUTH_SCHEMA))))
    start, end = _utc(F.col("p.start")), _utc(F.col("p.end"))
    missing = (F.col("p.schema_version").isNull() | _blank(F.col("p.fault_id")) | _blank(F.col("p.run_id"))
               | _blank(F.col("p.greenhouse_id")) | start.isNull())
    reason = (F.when(F.col("e.envelope_version").isNull(), F.lit("invalid_envelope"))
              .when(F.col("e.parse_error").isNotNull(), F.col("e.parse_error"))
              .when(missing | (F.col("p.schema_version") != 1) | ~F.col("p.fault").isin(*GROUND_TRUTH_FAULTS)
                    | ~F.col("p.phase").isin(*GROUND_TRUTH_PHASES), F.lit("invalid_schema")))
    ingest = F.to_timestamp(F.col("e.ingest_time"))
    return df.select(
        *_PROVENANCE,
        F.col("e.envelope_version").alias("envelope_version"), ingest.alias("ingest_time"),
        F.col("e.mqtt_topic").alias("mqtt_topic"), F.col("e.parse_error").alias("parse_error"),
        *[F.col(f"p.{c}").alias(c) for c in ("schema_version", "run_id", "boot_id", "fault_id", "fault", "phase",
                                             "trigger", "greenhouse_id", "zone_id", "sensor_type", "device_ids",
                                             "message_ids")],
        start.alias("start_time"), end.alias("end_time"), F.col("p.expected").alias("expected"),
        F.col("p.details").alias("details"), _utc(F.col("p.emitted_at")).alias("emitted_at"),
        _quality(reason).alias("quality"), reason.alias("error_reason"),
        F.current_timestamp().alias("processed_at"),
        F.to_date(F.coalesce(start, ingest, F.col("kafka_timestamp"))).alias("date"))


def irrigation_rows(kafka: DataFrame, kind_by_topic: dict) -> DataFrame:
    """Kafka lệnh bơm, kết quả lệnh và trạng thái bơm → dòng bronze/irrigation_events (Q6).

    `kind_by_topic`: topic → command | result | state. Lệnh là pump_command.v1 core ghi thẳng (không envelope); kết quả
    và trạng thái là raw_envelope.v1 của bridge, nhà kính/zone lấy từ MQTT topic. Mỗi record một dòng, kể cả hỏng.
    """
    kind = F.lit(None).cast("string")
    for topic, name in kind_by_topic.items():
        kind = F.when(F.col("kafka_topic") == topic, F.lit(name)).otherwise(kind)
    df = (_provenance(kafka).select(*_PROVENANCE, F.col("value").cast("string").alias("text"), kind.alias("kind"))
          .withColumn("e", F.when(F.col("kind") != "command", F.from_json(F.col("text"), ENVELOPE_SCHEMA)))
          .withColumn("payload", F.when(F.col("kind") == "command", F.col("text"))
                      .when(F.col("e.payload_encoding") == "text", F.col("e.payload")))
          .withColumn("p", F.from_json(F.col("payload"), IRRIGATION_PAYLOAD_SCHEMA)))
    gh = F.when(F.col("kind") == "command", F.col("p.greenhouse_id")).otherwise(
        F.nullif(F.regexp_extract(F.col("e.mqtt_topic"), ACTUATOR_TOPIC_RE, 1), F.lit("")))
    zone = F.when(F.col("kind") == "command", F.col("p.zone_id")).otherwise(
        F.nullif(F.regexp_extract(F.col("e.mqtt_topic"), ACTUATOR_TOPIC_RE, 2), F.lit("")))
    issued, expires, event = _utc(F.col("p.issued_at")), _utc(F.col("p.expires_at")), _utc(F.col("p.event_time"))
    command_bad = (_blank(F.col("p.command_id")) | _blank(F.col("p.greenhouse_id")) | _blank(F.col("p.zone_id"))
                   | ~F.coalesce(F.col("p.action").isin("on", "off"), F.lit(False))
                   | issued.isNull() | expires.isNull() | ~F.coalesce(F.col("p.actor").isin("user", "schedule", "auto"),
                                                                     F.lit(False))
                   | _blank(F.col("p.correlation_id")))
    device_bad = gh.isNull() | zone.isNull() | event.isNull() | _blank(F.col("p.boot_id")) | F.col("p.seq").isNull()
    state_bad = device_bad | ~F.coalesce(F.col("p.state").isin("on", "off"), F.lit(False))
    result_bad = (device_bad | _blank(F.col("p.command_id"))
                  | ~F.coalesce(F.col("p.result").isin("applied", "rejected", "expired", "failed"), F.lit(False)))
    reason = (F.when(F.col("kind") == "command", F.when(command_bad, F.lit("invalid_schema")))
              .when(F.col("e.envelope_version").isNull(), F.lit("invalid_envelope"))
              .when(F.col("e.parse_error").isNotNull(), F.col("e.parse_error"))
              .when((F.col("kind") == "state") & state_bad, F.lit("invalid_schema"))
              .when((F.col("kind") == "result") & result_bad, F.lit("invalid_schema")))
    ingest = F.to_timestamp(F.col("e.ingest_time"))
    when_happened = F.when(F.col("kind") == "command", issued).otherwise(event)
    return df.select(
        *_PROVENANCE,
        F.col("e.envelope_version").alias("envelope_version"), ingest.alias("ingest_time"),
        F.col("e.mqtt_topic").alias("mqtt_topic"), F.col("e.parse_error").alias("parse_error"),
        gh.alias("greenhouse_id"), zone.alias("zone_id"),
        *[F.col(f"p.{c}").alias(c) for c in ("command_id", "action", "duration_s", "actor", "correlation_id")],
        issued.alias("issued_at"), expires.alias("expires_at"),
        *[F.col(f"p.{c}").alias(c) for c in ("state", "result", "reason", "boot_id", "seq")],
        event.alias("event_time"),
        _quality(reason).alias("quality"), reason.alias("error_reason"),
        F.current_timestamp().alias("processed_at"),
        F.to_date(F.coalesce(when_happened, ingest, F.col("kafka_timestamp"))).alias("date"),
        F.coalesce(F.col("kind"), F.lit("unknown")).alias("kind"))


def latest_per_key(readings: DataFrame) -> DataFrame:
    """Bản ghi valid mới nhất mỗi (greenhouse, zone, sensor) trong DataFrame tĩnh (một micro-batch).

    Thứ tự: event_time, rồi seq (quy tắc trong redis_keys.json), rồi message_id để kết quả xác định.
    """
    newest = F.max_by(F.struct(*LATEST_FIELDS), F.struct("event_ts", "seq", "message_id"))
    return (readings.filter(F.col("quality") == "valid")
            .groupBy("greenhouse_id", "zone_id", "sensor_type")
            .agg(newest.alias("r"))
            .select("r.*"))


def cassandra_rows(readings: DataFrame, greenhouse_scope_key: str) -> DataFrame:
    """Bản ghi valid → dòng của `iot.sensor_readings` (Q2).

    Cảm biến scope nhà kính lưu `zone_id = greenhouse_scope_key` (`_greenhouse`) vì zone_id nằm trong khóa
    (ADR-0002). Khóa có `message_id`, nên ghi lại cùng bản tin (replay, at-least-once) cập nhật đúng dòng cũ
    với cùng giá trị thay vì sinh dòng mới. `day` theo ngày UTC của event_time.
    """
    return (readings.filter(F.col("quality") == "valid")
            .select(F.col("greenhouse_id"),
                    F.coalesce(F.col("zone_id"), F.lit(greenhouse_scope_key)).alias("zone_id"),
                    F.col("sensor_type"),
                    F.to_date("event_ts").alias("day"),
                    F.col("event_ts").alias("event_time"),
                    "message_id", "device_id", "scope", "value", "unit", "status", "quality", "seq", "boot_id",
                    "source",
                    F.to_timestamp("ingest_time").alias("ingest_time")))


# --- Q3: gộp cửa sổ 1 phút --------------------------------------------------------------------

def with_event_key(readings: DataFrame) -> DataFrame:
    """Thêm `event_key`: `EVENT_IDENTITY` gói thành một chuỗi JSON (không nhập nhằng dấu phân cách).

    Một cột chuỗi, không phải ba cột: khóa state của `dropDuplicatesWithinWatermark` giữ nguyên kiểu so với bản cũ
    (chỉ `message_id`), nên Q3 chạy tiếp được từ checkpoint đã có."""
    return readings.withColumn("event_key", F.to_json(F.struct(*EVENT_IDENTITY)))


def aggregate_1m(readings: DataFrame, greenhouse_scope_key: str, watermark: str = "2 minutes") -> DataFrame:
    """Bản valid → cửa sổ tumbling 1 phút theo event-time, mỗi bản tin (`EVENT_IDENTITY`) đếm một lần.

    Streaming (append): watermark rồi `dropDuplicatesWithinWatermark`, hai phép stateful nối nhau được Spark 3.5
    hỗ trợ ở append mode (không ở update mode). Cửa sổ chỉ được phát khi đã chốt: watermark = event_time lớn nhất
    đã thấy − `watermark`, nên độ trễ ≈ 1 phút + watermark. Bản ghi tới sau watermark bị bỏ ở speed layer (Spark
    đếm vào numRowsDroppedByWatermark), batch job tính lại từ lịch sử. DataFrame tĩnh (batch job, test) không hỗ
    trợ dropDuplicatesWithinWatermark nên dùng dropDuplicates: cùng ngữ nghĩa "mỗi bản tin một lần".
    """
    valid = with_event_key(readings.filter(F.col("quality") == "valid"))
    if valid.isStreaming:
        valid = valid.withWatermark("event_ts", watermark).dropDuplicatesWithinWatermark(["event_key"])
    else:
        valid = valid.dropDuplicates(["event_key"])
    return (valid.groupBy(F.window("event_ts", "1 minute").alias("w"), F.col("greenhouse_id"),
                          F.coalesce(F.col("zone_id"), F.lit(greenhouse_scope_key)).alias("zone_id"), F.col("sensor_type"))
            .agg(F.avg("value").alias("avg_value"), F.min("value").alias("min_value"),
                 F.max("value").alias("max_value"), F.stddev_samp("value").alias("stddev_value"),
                 F.count(F.lit(1)).alias("count")))


def agg_rows(aggregates: DataFrame) -> DataFrame:
    """Kết quả `aggregate_1m` → dòng của `iot.sensor_agg_1m`. Chỉ cửa sổ đã chốt nên `is_final = true`."""
    return aggregates.select(
        "greenhouse_id", "sensor_type", F.to_date(F.col("w.start")).alias("day"),
        F.col("w.start").alias("window_start"), "zone_id", F.col("w.end").alias("window_end"),
        "avg_value", "min_value", "max_value", "stddev_value", "count", F.lit(True).alias("is_final"))


# --- Q4: đầu vào bộ luật cảnh báo --------------------------------------------------------------

ALERT_INPUT_COLUMNS = ("greenhouse_id", "zone_id", "sensor_type", "kind", "ts", "value", "status", "quality",
                       "error_reason", "pump_state")


# event_time không tin được: luật cảnh báo xếp bản ghi theo event_time và bỏ bản cũ hơn bản đã xử lý, nên một bản ghi
# năm 2099 sẽ làm mọi bản ghi thật sau đó của thiết bị bị coi là trễ.
UNTRUSTED_EVENT_TIME = ("future_event", "naive_timestamp", "invalid_timestamp")
# Bản tin khai sai mã không nói gì về thiết bị mà nó mạo nhận: tính vào thì che mất `device_silent` của thiết bị thật.
UNTRUSTED_IDENTITY = ("identity_mismatch",)


def alert_inputs_from_readings(readings: DataFrame) -> DataFrame:
    """Bản ghi (cả invalid) có đủ thiết bị, danh tính và event_time tin được → đầu vào luật cảnh báo, ts là epoch ms."""
    trusted = ~F.coalesce(F.col("error_reason"), F.lit("")).isin(*UNTRUSTED_EVENT_TIME, *UNTRUSTED_IDENTITY)
    return (readings.filter(F.col("greenhouse_id").isNotNull() & F.col("sensor_type").isNotNull()
                            & F.col("event_ts").isNotNull() & trusted)
            .select("greenhouse_id", "zone_id", "sensor_type", F.lit("reading").alias("kind"),
                    F.unix_millis("event_ts").alias("ts"), "value", "status", "quality", "error_reason",
                    F.lit(None).cast("string").alias("pump_state")))


def parse_pump_states(raw: DataFrame) -> DataFrame:
    """Kafka `iot.actuator.state` (raw_envelope.v1 + pump_state.v1) → đầu vào luật bơm của thiết bị water_flow
    cùng zone. Bản tin hỏng, sai topic hay state khác on/off bị bỏ."""
    from .schemas import ENVELOPE_SCHEMA, PUMP_STATE_SCHEMA

    _require_utc(raw)
    topic_re = r"^greenhouse/(gh[0-9]{2})/(z[0-9]+)/actuator/pump/state$"
    env = raw.select(F.from_json(F.col("value").cast("string"), ENVELOPE_SCHEMA).alias("e"))
    p = F.from_json(F.col("e.payload"), PUMP_STATE_SCHEMA)
    df = env.select(F.regexp_extract("e.mqtt_topic", topic_re, 1).alias("greenhouse_id"),
                    F.regexp_extract("e.mqtt_topic", topic_re, 2).alias("zone_id"),
                    F.when(F.col("e.parse_error").isNull() & (F.col("e.payload_encoding") == "text"), p).alias("p"))
    return (df.filter((F.col("greenhouse_id") != "") & F.col("p.state").isin("on", "off")
                      & F.col("p.event_time").rlike(TZ_SUFFIX) & F.to_timestamp("p.event_time").isNotNull())
            .select("greenhouse_id", "zone_id", F.lit("water_flow").alias("sensor_type"), F.lit("pump").alias("kind"),
                    F.unix_millis(F.to_timestamp("p.event_time")).alias("ts"), F.lit(None).cast("double").alias("value"),
                    F.lit(None).cast("string").alias("status"), F.lit(None).cast("string").alias("quality"),
                    F.lit(None).cast("string").alias("error_reason"), F.col("p.state").alias("pump_state")))


def alert_rows(events: DataFrame, greenhouse_scope_key: str) -> DataFrame:
    """Sự kiện cảnh báo → dòng `iot.alerts`, một dòng mỗi alert_id: transition cuối trong batch thắng (opened rồi
    resolved trong cùng batch ghi ra resolved). Khóa theo started_at nên các transition sau ghi đè đúng dòng."""
    rank = F.when(F.col("transition") == "opened", 0).when(F.col("transition") == "changed", 1).otherwise(2)
    last = (events.withColumn("_order", F.struct(F.to_timestamp("event_time"), rank))
            .groupBy("alert_id").agg(F.max_by(F.struct(*ALERT_EVENT_FIELDS), F.col("_order")).alias("a"))
            .select("a.*"))
    started = F.to_timestamp("started_at")
    return last.select("greenhouse_id", F.to_date(started).alias("day"), started.alias("event_time"), "alert_id",
                       F.coalesce(F.col("zone_id"), F.lit(greenhouse_scope_key)).alias("zone_id"), "device_id",
                       "sensor_type", "rule", "severity", "value", "threshold", "message", "resolved",
                       F.to_timestamp("resolved_at").alias("resolved_at"))
