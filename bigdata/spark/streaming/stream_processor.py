"""Spark Structured Streaming: Kafka `iot.sensor.raw` → Q5 serving (Redis), Q2 raw, Q3 aggregate, Q4 alerts.

    spark-submit --master 'local[4]' streaming/stream_processor.py

Các query độc lập trong cùng một ứng dụng, mỗi query có checkpoint và offset riêng:

- **Q5** (mỗi 5 s): parse, kiểm tra theo catalog, lấy bản valid mới nhất mỗi (gh, zone, sensor) bằng
  `max_by`, ghi Redis bằng Lua có điều kiện. Lần chạy đầu bắt đầu từ `latest`.
- **Q2** (mỗi 5 s): cùng transform, ghi mọi bản valid vào `iot.sensor_readings` bằng Spark Cassandra
  Connector. Khóa có `message_id` nên batch chạy lại chỉ ghi đè đúng dòng cũ. Lần chạy đầu bắt đầu từ
  `earliest` để lấy lại lịch sử còn trong retention của Kafka. Offset đã hết retention thì query dừng
  (`failOnDataLoss`), không im lặng bỏ lịch sử.
- **Q3** (append): bản valid → watermark 2 phút → `dropDuplicatesWithinWatermark(message_id)` → cửa sổ 1 phút →
  `iot.sensor_agg_1m` với `is_final = true`. Chỉ ghi cửa sổ đã chốt (độ trễ ≈ 1 phút + watermark); bản ghi trễ hơn
  watermark bị bỏ và được log mỗi phút (numRowsDroppedByWatermark). Bắt đầu từ `earliest`.
- **Q4**: bản ghi (cả invalid) + trạng thái bơm (`iot.actuator.state`, từ `earliest` để có trạng thái hiện tại) →
  `applyInPandasWithState` theo thiết bị (luật trong `alert_rules.py`) → Kafka `iot.alerts` (alert.v1) và
  Cassandra `iot.alerts`. Bản ghi cảm biến bắt đầu từ `latest`: cảnh báo là thời gian thực, không phát lại quá khứ.

Mỗi 10 s driver ghi metrics cửa sổ 1 phút vào Redis `pipeline:metrics:latest` (`pipeline_metrics.py`, A03-07).

Một query lỗi thì cả tiến trình thoát mã ≠ 0; container khởi động lại và các query đọc tiếp từ checkpoint.
"""
import logging
import os
import pathlib
import signal
import sys
import time
from dataclasses import dataclass
from typing import Mapping

if __package__ in (None, ""):  # chạy bằng spark-submit đường dẫn file
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common.catalog import catalog_path, load_catalog  # noqa: E402
from common.transforms import (ALERT_EVENT_FIELDS, agg_rows, aggregate_1m, alert_inputs_from_readings,  # noqa: E402
                               alert_rows, cassandra_rows, catalog_frame, latest_per_key, parse_pump_states,
                               parse_readings)
from streaming.pipeline_metrics import PipelineMetrics  # noqa: E402
from streaming.redis_latest import RedisLatestWriter  # noqa: E402

log = logging.getLogger("stream_processor")

OFFSET_CHOICES = ("latest", "earliest")


@dataclass(frozen=True)
class Config:
    kafka_bootstrap: str
    kafka_topic: str
    starting_offsets: str
    max_offsets_per_trigger: int
    fail_on_data_loss: bool
    trigger_interval: str
    checkpoint_dir: str
    redis_host: str
    redis_port: int
    redis_db: int
    redis_password: str
    greenhouse_tz: str
    greenhouse_scope_key: str
    max_future_s: int
    shuffle_partitions: int
    heartbeat_file: str
    q5_enabled: bool = True
    q2_enabled: bool = True
    q2_starting_offsets: str = "earliest"
    q2_max_offsets_per_trigger: int = 50000
    q2_fail_on_data_loss: bool = True
    cassandra_host: str = "cassandra"
    cassandra_port: int = 9042
    cassandra_keyspace: str = "iot"
    cassandra_table: str = "sensor_readings"
    q3_enabled: bool = True
    q3_starting_offsets: str = "earliest"
    q3_watermark: str = "2 minutes"
    q4_enabled: bool = True
    q4_starting_offsets: str = "latest"
    kafka_state_topic: str = "iot.actuator.state"
    kafka_alerts_topic: str = "iot.alerts"


def config_from_env(catalog: dict, env: Mapping[str, str] = os.environ) -> Config:
    def get(name: str, default: str) -> str:
        value = env.get(name)
        return default if value is None or value == "" else value

    def flag(name: str, default: str) -> bool:
        return get(name, default).lower() in ("1", "true", "yes", "on")

    starting = get("Q5_STARTING_OFFSETS", "latest")
    q2_starting = get("Q2_STARTING_OFFSETS", "earliest")
    q3_starting = get("Q3_STARTING_OFFSETS", "earliest")
    q4_starting = get("Q4_STARTING_OFFSETS", "latest")
    for name, value in (("Q5_STARTING_OFFSETS", starting), ("Q2_STARTING_OFFSETS", q2_starting),
                        ("Q3_STARTING_OFFSETS", q3_starting), ("Q4_STARTING_OFFSETS", q4_starting)):
        if value not in OFFSET_CHOICES:
            raise ValueError(f"{name} phải là latest hoặc earliest")
    return Config(
        kafka_bootstrap=get("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"),
        kafka_topic=get("KAFKA_SENSOR_TOPIC", "iot.sensor.raw"),
        starting_offsets=starting,
        max_offsets_per_trigger=int(get("MAX_OFFSETS_PER_TRIGGER", "200000")),
        # Serving chỉ cần bản mới nhất: offset đã hết retention thì bỏ qua thay vì dừng query.
        fail_on_data_loss=flag("Q5_FAIL_ON_DATA_LOSS", "false"),
        trigger_interval=get("TRIGGER_INTERVAL", "5 seconds"),
        checkpoint_dir=get("CHECKPOINT_DIR", "/checkpoints"),
        redis_host=get("REDIS_HOST", "redis"),
        redis_port=int(get("REDIS_PORT", "6379")),
        redis_db=int(get("REDIS_DB", "0")),
        redis_password=env.get("REDIS_PASSWORD", ""),
        # Mặc định theo topology.timezone của catalog; env chỉ để ghi đè.
        greenhouse_tz=get("GREENHOUSE_TZ", catalog["topology"]["timezone"]),
        greenhouse_scope_key=catalog["topology"]["greenhouse_scope_key"],
        max_future_s=int(get("MAX_FUTURE_S", "60")),
        shuffle_partitions=int(get("SPARK_SHUFFLE_PARTITIONS", "4")),
        heartbeat_file=get("HEARTBEAT_FILE", "/tmp/spark-streaming.heartbeat"),
        q5_enabled=flag("Q5_ENABLED", "true"),
        q2_enabled=flag("Q2_ENABLED", "true"),
        q2_starting_offsets=q2_starting,
        q2_max_offsets_per_trigger=int(get("Q2_MAX_OFFSETS_PER_TRIGGER", "50000")),
        # Lịch sử: offset hết retention là mất dữ liệu thật, phải dừng để người vận hành biết.
        q2_fail_on_data_loss=flag("Q2_FAIL_ON_DATA_LOSS", "true"),
        cassandra_host=get("CASSANDRA_HOST", "cassandra"),
        cassandra_port=int(get("CASSANDRA_PORT", "9042")),
        cassandra_keyspace=get("CASSANDRA_KEYSPACE", "iot"),
        cassandra_table=get("CASSANDRA_READINGS_TABLE", "sensor_readings"),
        q3_enabled=flag("Q3_ENABLED", "true"),
        q3_starting_offsets=q3_starting,
        q3_watermark=get("Q3_WATERMARK", "2 minutes"),
        q4_enabled=flag("Q4_ENABLED", "true"),
        q4_starting_offsets=q4_starting,
        kafka_state_topic=get("KAFKA_STATE_TOPIC", "iot.actuator.state"),
        kafka_alerts_topic=get("KAFKA_ALERTS_TOPIC", "iot.alerts"),
    )


def build_spark(cfg: Config):
    from pyspark.sql import SparkSession

    from common import cassandra_conf

    builder = (SparkSession.builder.appName("greenhouse-stream-processor")
               .config("spark.sql.session.timeZone", "UTC")
               .config("spark.sql.shuffle.partitions", str(cfg.shuffle_partitions))
               .config("spark.sql.streaming.stopGracefullyOnShutdown", "true")
               .config("spark.scheduler.mode", "FAIR"))
    # Host/port lấy từ Config; đăng nhập và TLS từ env CASSANDRA_* (common/cassandra_conf.py).
    spark = cassandra_conf.configure(builder, host=cfg.cassandra_host, port=cfg.cassandra_port).getOrCreate()
    spark.sparkContext.setLogLevel("WARN")
    return spark


def kafka_stream(spark, cfg: Config, starting_offsets: str, max_offsets: int, fail_on_data_loss: bool,
                 topic: str = None):
    return (spark.readStream.format("kafka")
            .option("kafka.bootstrap.servers", cfg.kafka_bootstrap)
            .option("subscribe", topic or cfg.kafka_topic)
            .option("startingOffsets", starting_offsets)
            .option("maxOffsetsPerTrigger", str(max_offsets))
            .option("failOnDataLoss", str(fail_on_data_loss).lower())
            .load()
            .select("value"))


def quality_counts(readings):
    """(tổng record, {error_reason: số record invalid}) trong một Spark job."""
    rows = readings.groupBy("quality", "error_reason").count().collect()
    return sum(r["count"] for r in rows), {r["error_reason"]: r["count"] for r in rows if r["quality"] == "invalid"}


def quality_counts_with_samples(readings, sample_limit: int):
    """Như `quality_counts`, kèm tối đa `sample_limit` cặp (event_time ms, ingest_time ms) của bản valid để đo độ
    trễ. Cùng một Spark job với phép đếm, không thêm job nào cho mỗi batch."""
    from pyspark.sql import functions as F

    sample = F.struct(F.unix_millis("event_ts").alias("e"), F.unix_millis(F.to_timestamp("ingest_time")).alias("i"))
    rows = (readings.groupBy("quality", "error_reason")
            .agg(F.count(F.lit(1)).alias("count"), F.slice(F.collect_list(sample), 1, sample_limit).alias("samples"))
            .collect())
    samples = [(s["e"], s["i"]) for r in rows if r["quality"] == "valid" for s in r["samples"]]
    return (sum(r["count"] for r in rows), {r["error_reason"]: r["count"] for r in rows if r["quality"] == "invalid"},
            samples)


def start_q5(spark, cfg: Config, catalog, writer: RedisLatestWriter, metrics: PipelineMetrics):
    def process(batch_df, batch_id: int) -> None:
        started = time.monotonic()
        spark.sparkContext.setLocalProperty("spark.scheduler.pool", "q5_serving")
        try:
            readings = parse_readings(batch_df, catalog, cfg.greenhouse_tz, cfg.max_future_s).persist()
            try:
                total, invalid, samples = quality_counts_with_samples(readings, metrics.max_samples_per_batch)
                latest = [row.asDict() for row in latest_per_key(readings).collect()]
            finally:
                readings.unpersist()
            result = writer.write(latest)
            metrics.record_q5_batch(time.time(), samples, total, sum(invalid.values()))
            log.info("q5 batch %d: %d record (%d invalid %s), %d key, ghi %d, bỏ %d cũ hơn, %.0f ms",
                     batch_id, total, sum(invalid.values()), invalid or "", len(latest),
                     result.updated, result.stale, (time.monotonic() - started) * 1000)
        finally:
            spark.sparkContext.setLocalProperty("spark.scheduler.pool", None)

    raw = kafka_stream(spark, cfg, cfg.starting_offsets, cfg.max_offsets_per_trigger, cfg.fail_on_data_loss)
    return (raw.writeStream.queryName("q5_serving")
            .foreachBatch(process)
            .option("checkpointLocation", os.path.join(cfg.checkpoint_dir, "q5_serving"))
            .trigger(processingTime=cfg.trigger_interval)
            .start())


def start_q2(spark, cfg: Config, catalog):
    def process(batch_df, batch_id: int) -> None:
        started = time.monotonic()
        readings = parse_readings(batch_df, catalog, cfg.greenhouse_tz, cfg.max_future_s).persist()
        try:
            total, invalid = quality_counts(readings)
            rows = cassandra_rows(readings, cfg.greenhouse_scope_key)
            (rows.write.format("org.apache.spark.sql.cassandra")
             .options(keyspace=cfg.cassandra_keyspace, table=cfg.cassandra_table)
             .mode("append")
             .save())
        finally:
            readings.unpersist()
        written = total - sum(invalid.values())
        log.info("q2 batch %d: %d record → %d dòng %s.%s (%d invalid %s), %.0f ms",
                 batch_id, total, written, cfg.cassandra_keyspace, cfg.cassandra_table, sum(invalid.values()),
                 invalid or "", (time.monotonic() - started) * 1000)

    raw = kafka_stream(spark, cfg, cfg.q2_starting_offsets, cfg.q2_max_offsets_per_trigger, cfg.q2_fail_on_data_loss)
    return (raw.writeStream.queryName("q2_raw_cassandra")
            .foreachBatch(process)
            .option("checkpointLocation", os.path.join(cfg.checkpoint_dir, "q2_raw_cassandra"))
            .trigger(processingTime=cfg.trigger_interval)
            .start())


def write_cassandra(df, cfg: Config, table: str) -> None:
    (df.write.format("org.apache.spark.sql.cassandra")
     .options(keyspace=cfg.cassandra_keyspace, table=table)
     .mode("append")
     .save())


def start_q3(spark, cfg: Config, catalog):
    def process(batch_df, batch_id: int) -> None:
        started = time.monotonic()
        rows = agg_rows(batch_df).persist()
        try:
            count = rows.count()
            if count:
                write_cassandra(rows, cfg, "sensor_agg_1m")
        finally:
            rows.unpersist()
        if count:
            log.info("q3 batch %d: %d cửa sổ 1 phút đã chốt → %s.sensor_agg_1m, %.0f ms", batch_id, count,
                     cfg.cassandra_keyspace, (time.monotonic() - started) * 1000)

    raw = kafka_stream(spark, cfg, cfg.q3_starting_offsets, cfg.q2_max_offsets_per_trigger, cfg.q2_fail_on_data_loss)
    readings = parse_readings(raw, catalog, cfg.greenhouse_tz, cfg.max_future_s)
    aggregates = aggregate_1m(readings, cfg.greenhouse_scope_key, cfg.q3_watermark)
    return (aggregates.writeStream.queryName("q3_agg_1m")
            .outputMode("append")
            .foreachBatch(process)
            .option("checkpointLocation", os.path.join(cfg.checkpoint_dir, "q3_agg_1m"))
            .trigger(processingTime=cfg.trigger_interval)
            .start())


def start_q4(spark, cfg: Config, catalog, catalog_doc: dict):
    from pyspark.sql import functions as F
    from pyspark.sql.streaming.state import GroupStateTimeout

    from common.schemas import ALERT_EVENT_SCHEMA, ALERT_STATE_SCHEMA
    from streaming.alert_stream import make_alert_function

    definitions = {s["sensor_type"]: s for s in catalog_doc["sensors"]}

    def process(batch_df, batch_id: int) -> None:
        started = time.monotonic()
        events = batch_df.persist()
        try:
            counts = {(r["rule"], r["transition"]): r["count"]
                      for r in events.groupBy("rule", "transition").count().collect()}
            if counts:
                payload = F.to_json(F.struct(*ALERT_EVENT_FIELDS), {"ignoreNullFields": "false"})
                (events.select(F.col("greenhouse_id").alias("key"), payload.alias("value"))
                 .write.format("kafka")
                 .option("kafka.bootstrap.servers", cfg.kafka_bootstrap)
                 .option("topic", cfg.kafka_alerts_topic)
                 .save())
                write_cassandra(alert_rows(events, cfg.greenhouse_scope_key), cfg, "alerts")
        finally:
            events.unpersist()
        if counts:
            log.info("q4 batch %d: %d sự kiện cảnh báo %s → %s + %s.alerts, %.0f ms", batch_id, sum(counts.values()),
                     {f"{rule}/{transition}": n for (rule, transition), n in sorted(counts.items())},
                     cfg.kafka_alerts_topic, cfg.cassandra_keyspace, (time.monotonic() - started) * 1000)

    readings = parse_readings(kafka_stream(spark, cfg, cfg.q4_starting_offsets, cfg.max_offsets_per_trigger, False),
                              catalog, cfg.greenhouse_tz, cfg.max_future_s)
    pumps = parse_pump_states(kafka_stream(spark, cfg, "earliest", cfg.max_offsets_per_trigger, False,
                                           topic=cfg.kafka_state_topic))
    inputs = alert_inputs_from_readings(readings).unionByName(pumps)
    events = (inputs.groupBy("greenhouse_id", "zone_id", "sensor_type")
              .applyInPandasWithState(make_alert_function(definitions), ALERT_EVENT_SCHEMA, ALERT_STATE_SCHEMA,
                                      "append", GroupStateTimeout.ProcessingTimeTimeout))
    return (events.writeStream.queryName("q4_alerts")
            .outputMode("append")
            .foreachBatch(process)
            .option("checkpointLocation", os.path.join(cfg.checkpoint_dir, "q4_alerts"))
            .trigger(processingTime=cfg.trigger_interval)
            .start())


def log_progress(queries) -> None:
    """Watermark và số bản ghi bị bỏ vì tới sau watermark (late metrics của Q3)."""
    for query in queries:
        progress = query.lastProgress
        if not progress or not progress.get("stateOperators"):
            continue
        dropped = sum(op.get("numRowsDroppedByWatermark", 0) for op in progress["stateOperators"])
        state_rows = sum(op.get("numRowsTotal", 0) for op in progress["stateOperators"])
        watermark = progress.get("eventTime", {}).get("watermark")
        log.info("tiến độ %s: watermark %s, state %d dòng, bỏ vì trễ (batch gần nhất) %d, %.1f record/s",
                 query.name, watermark or "-", state_rows, dropped, progress.get("processedRowsPerSecond") or 0)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    catalog_doc = load_catalog()
    cfg = config_from_env(catalog_doc)
    if not (cfg.q5_enabled or cfg.q2_enabled or cfg.q3_enabled or cfg.q4_enabled):
        raise ValueError("Q2/Q3/Q4/Q5 đều tắt: không có query nào để chạy")
    spark = build_spark(cfg)
    catalog = catalog_frame(spark, catalog_doc).cache()
    log.info("Kafka %s '%s', catalog %s v%s, tz %s, checkpoint %s", cfg.kafka_bootstrap, cfg.kafka_topic,
             catalog_path(), catalog_doc["catalog_version"], cfg.greenhouse_tz, cfg.checkpoint_dir)

    import redis

    client = redis.Redis(host=cfg.redis_host, port=cfg.redis_port, db=cfg.redis_db,
                         password=cfg.redis_password or None, socket_timeout=10)
    metrics = PipelineMetrics()
    queries = []
    if cfg.q5_enabled:
        client.ping()  # Redis không sẵn sàng thì dừng ngay để container khởi động lại
        queries.append(start_q5(spark, cfg, catalog, RedisLatestWriter(client), metrics))
        log.info("Q5 (%s) → Redis %s:%d/%d", cfg.starting_offsets, cfg.redis_host, cfg.redis_port, cfg.redis_db)
    if cfg.q2_enabled:
        queries.append(start_q2(spark, cfg, catalog))
        log.info("Q2 (%s, tối đa %d record/batch, failOnDataLoss=%s) → Cassandra %s:%d %s.%s",
                 cfg.q2_starting_offsets, cfg.q2_max_offsets_per_trigger, cfg.q2_fail_on_data_loss,
                 cfg.cassandra_host, cfg.cassandra_port, cfg.cassandra_keyspace, cfg.cassandra_table)
    if cfg.q3_enabled:
        queries.append(start_q3(spark, cfg, catalog))
        log.info("Q3 (%s, watermark %s) → Cassandra %s.sensor_agg_1m (chỉ cửa sổ đã chốt)", cfg.q3_starting_offsets,
                 cfg.q3_watermark, cfg.cassandra_keyspace)
    if cfg.q4_enabled:
        queries.append(start_q4(spark, cfg, catalog, catalog_doc))
        log.info("Q4 (cảm biến %s, trạng thái bơm earliest) → Kafka %s + Cassandra %s.alerts", cfg.q4_starting_offsets,
                 cfg.kafka_alerts_topic, cfg.cassandra_keyspace)

    stopping = []

    def on_signal(signum, _frame):
        log.info("Nhận tín hiệu %d, dừng query sau batch hiện tại", signum)
        stopping.append(signum)
        for query in queries:
            query.stop()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    heartbeat = pathlib.Path(cfg.heartbeat_file)
    last_progress_log = time.monotonic()
    # awaitAnyTermination ném StreamingQueryException khi một query lỗi: tiến trình thoát mã ≠ 0.
    while not spark.streams.awaitAnyTermination(10):
        if all(query.isActive for query in queries):
            heartbeat.touch()
        metrics.publish(client, queries)  # Redis lỗi chỉ ghi log, không dừng stream
        if time.monotonic() - last_progress_log >= 60:
            last_progress_log = time.monotonic()
            log_progress(queries)
    for query in queries:  # một query dừng (không lỗi): dừng nốt phần còn lại rồi thoát
        query.stop()
    spark.stop()
    return 0 if stopping else 1


if __name__ == "__main__":
    sys.exit(main())
