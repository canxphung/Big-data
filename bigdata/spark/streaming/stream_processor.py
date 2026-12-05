"""Spark Structured Streaming: Kafka `iot.sensor.raw` → Q5 serving (Redis latest) và Q2 raw (Cassandra).

    spark-submit --master local[2] streaming/stream_processor.py

Hai query độc lập trong cùng một ứng dụng, mỗi query có checkpoint và offset riêng:

- **Q5** (mỗi 5 s): parse, kiểm tra theo catalog, lấy bản valid mới nhất mỗi (gh, zone, sensor) bằng
  `max_by`, ghi Redis bằng Lua có điều kiện. Lần chạy đầu bắt đầu từ `latest`.
- **Q2** (mỗi 5 s): cùng transform, ghi mọi bản valid vào `iot.sensor_readings` bằng Spark Cassandra
  Connector. Khóa có `message_id` nên batch chạy lại chỉ ghi đè đúng dòng cũ. Lần chạy đầu bắt đầu từ
  `earliest` để lấy lại lịch sử còn trong retention của Kafka. Offset đã hết retention thì query dừng
  (`failOnDataLoss`), không im lặng bỏ lịch sử.

Một query lỗi thì cả tiến trình thoát mã ≠ 0; container khởi động lại và cả hai đọc tiếp từ checkpoint.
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
from common.transforms import cassandra_rows, catalog_frame, latest_per_key, parse_readings  # noqa: E402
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


def config_from_env(catalog: dict, env: Mapping[str, str] = os.environ) -> Config:
    def get(name: str, default: str) -> str:
        value = env.get(name)
        return default if value is None or value == "" else value

    def flag(name: str, default: str) -> bool:
        return get(name, default).lower() in ("1", "true", "yes", "on")

    starting = get("Q5_STARTING_OFFSETS", "latest")
    q2_starting = get("Q2_STARTING_OFFSETS", "earliest")
    for name, value in (("Q5_STARTING_OFFSETS", starting), ("Q2_STARTING_OFFSETS", q2_starting)):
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
    )


def build_spark(cfg: Config):
    from pyspark.sql import SparkSession

    spark = (SparkSession.builder.appName("greenhouse-stream-processor")
             .config("spark.sql.session.timeZone", "UTC")
             .config("spark.sql.shuffle.partitions", str(cfg.shuffle_partitions))
             .config("spark.sql.streaming.stopGracefullyOnShutdown", "true")
             .config("spark.cassandra.connection.host", cfg.cassandra_host)
             .config("spark.cassandra.connection.port", str(cfg.cassandra_port))
             .getOrCreate())
    spark.sparkContext.setLogLevel("WARN")
    return spark


def kafka_stream(spark, cfg: Config, starting_offsets: str, max_offsets: int, fail_on_data_loss: bool):
    return (spark.readStream.format("kafka")
            .option("kafka.bootstrap.servers", cfg.kafka_bootstrap)
            .option("subscribe", cfg.kafka_topic)
            .option("startingOffsets", starting_offsets)
            .option("maxOffsetsPerTrigger", str(max_offsets))
            .option("failOnDataLoss", str(fail_on_data_loss).lower())
            .load()
            .select("value"))


def quality_counts(readings):
    """(tổng record, {error_reason: số record invalid}) trong một Spark job."""
    rows = readings.groupBy("quality", "error_reason").count().collect()
    return sum(r["count"] for r in rows), {r["error_reason"]: r["count"] for r in rows if r["quality"] == "invalid"}


def start_q5(spark, cfg: Config, catalog, writer: RedisLatestWriter):
    def process(batch_df, batch_id: int) -> None:
        started = time.monotonic()
        readings = parse_readings(batch_df, catalog, cfg.greenhouse_tz, cfg.max_future_s).persist()
        try:
            total, invalid = quality_counts(readings)
            latest = [row.asDict() for row in latest_per_key(readings).collect()]
        finally:
            readings.unpersist()
        result = writer.write(latest)
        log.info("q5 batch %d: %d record (%d invalid %s), %d key, ghi %d, bỏ %d cũ hơn, %.0f ms",
                 batch_id, total, sum(invalid.values()), invalid or "", len(latest),
                 result.updated, result.stale, (time.monotonic() - started) * 1000)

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


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    catalog_doc = load_catalog()
    cfg = config_from_env(catalog_doc)
    if not (cfg.q5_enabled or cfg.q2_enabled):
        raise ValueError("Q5_ENABLED và Q2_ENABLED đều tắt: không có query nào để chạy")
    spark = build_spark(cfg)
    catalog = catalog_frame(spark, catalog_doc).cache()
    log.info("Kafka %s '%s', catalog %s v%s, tz %s, checkpoint %s", cfg.kafka_bootstrap, cfg.kafka_topic,
             catalog_path(), catalog_doc["catalog_version"], cfg.greenhouse_tz, cfg.checkpoint_dir)

    queries = []
    if cfg.q5_enabled:
        import redis

        client = redis.Redis(host=cfg.redis_host, port=cfg.redis_port, db=cfg.redis_db,
                             password=cfg.redis_password or None, socket_timeout=10)
        client.ping()  # Redis không sẵn sàng thì dừng ngay để container khởi động lại
        queries.append(start_q5(spark, cfg, catalog, RedisLatestWriter(client)))
        log.info("Q5 (%s) → Redis %s:%d/%d", cfg.starting_offsets, cfg.redis_host, cfg.redis_port, cfg.redis_db)
    if cfg.q2_enabled:
        queries.append(start_q2(spark, cfg, catalog))
        log.info("Q2 (%s, tối đa %d record/batch, failOnDataLoss=%s) → Cassandra %s:%d %s.%s",
                 cfg.q2_starting_offsets, cfg.q2_max_offsets_per_trigger, cfg.q2_fail_on_data_loss,
                 cfg.cassandra_host, cfg.cassandra_port, cfg.cassandra_keyspace, cfg.cassandra_table)

    stopping = []

    def on_signal(signum, _frame):
        log.info("Nhận tín hiệu %d, dừng query sau batch hiện tại", signum)
        stopping.append(signum)
        for query in queries:
            query.stop()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    heartbeat = pathlib.Path(cfg.heartbeat_file)
    # awaitAnyTermination ném StreamingQueryException khi một query lỗi: tiến trình thoát mã ≠ 0.
    while not spark.streams.awaitAnyTermination(10):
        if all(query.isActive for query in queries):
            heartbeat.touch()
    for query in queries:  # một query dừng (không lỗi): dừng nốt phần còn lại rồi thoát
        query.stop()
    spark.stop()
    return 0 if stopping else 1


if __name__ == "__main__":
    sys.exit(main())
