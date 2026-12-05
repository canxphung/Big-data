"""Spark Structured Streaming: Kafka `iot.sensor.raw` → Q5 serving (Redis latest).

    spark-submit --master local[2] streaming/stream_processor.py

Mỗi micro-batch (mặc định 5 s): parse envelope + payload, kiểm tra theo catalog, tính status, lấy
bản ghi valid mới nhất mỗi (gh, zone, sensor) bằng `max_by`, rồi ghi Redis bằng Lua có điều kiện.
Checkpoint giữ offset Kafka; restart sẽ đọc tiếp và batch chạy lại không làm latest lùi thời gian.
Q1/Q2 (bronze, Cassandra) dùng lại `common.transforms.parse_readings` khi có storage.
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
from common.transforms import catalog_frame, latest_per_key, parse_readings  # noqa: E402
from streaming.redis_latest import RedisLatestWriter  # noqa: E402

log = logging.getLogger("stream_processor")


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
    max_future_s: int
    shuffle_partitions: int
    heartbeat_file: str


def config_from_env(catalog: dict, env: Mapping[str, str] = os.environ) -> Config:
    def get(name: str, default: str) -> str:
        value = env.get(name)
        return default if value is None or value == "" else value

    starting = get("Q5_STARTING_OFFSETS", "latest")
    if starting not in ("latest", "earliest"):
        raise ValueError("Q5_STARTING_OFFSETS phải là latest hoặc earliest")
    return Config(
        kafka_bootstrap=get("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"),
        kafka_topic=get("KAFKA_SENSOR_TOPIC", "iot.sensor.raw"),
        starting_offsets=starting,
        max_offsets_per_trigger=int(get("MAX_OFFSETS_PER_TRIGGER", "200000")),
        # Serving chỉ cần bản mới nhất: offset đã hết retention thì bỏ qua thay vì dừng query.
        fail_on_data_loss=get("Q5_FAIL_ON_DATA_LOSS", "false").lower() == "true",
        trigger_interval=get("TRIGGER_INTERVAL", "5 seconds"),
        checkpoint_dir=get("CHECKPOINT_DIR", "/checkpoints"),
        redis_host=get("REDIS_HOST", "redis"),
        redis_port=int(get("REDIS_PORT", "6379")),
        redis_db=int(get("REDIS_DB", "0")),
        redis_password=env.get("REDIS_PASSWORD", ""),
        # Mặc định theo topology.timezone của catalog; env chỉ để ghi đè.
        greenhouse_tz=get("GREENHOUSE_TZ", catalog["topology"]["timezone"]),
        max_future_s=int(get("MAX_FUTURE_S", "60")),
        shuffle_partitions=int(get("SPARK_SHUFFLE_PARTITIONS", "4")),
        heartbeat_file=get("HEARTBEAT_FILE", "/tmp/spark-streaming.heartbeat"),
    )


def build_spark(cfg: Config):
    from pyspark.sql import SparkSession

    spark = (SparkSession.builder.appName("greenhouse-stream-processor")
             .config("spark.sql.session.timeZone", "UTC")
             .config("spark.sql.shuffle.partitions", str(cfg.shuffle_partitions))
             .config("spark.sql.streaming.stopGracefullyOnShutdown", "true")
             .getOrCreate())
    spark.sparkContext.setLogLevel("WARN")
    return spark


def start_q5(spark, cfg: Config, catalog_doc: dict, writer: RedisLatestWriter):
    catalog = catalog_frame(spark, catalog_doc).cache()

    def process(batch_df, batch_id: int) -> None:
        started = time.monotonic()
        readings = parse_readings(batch_df, catalog, cfg.greenhouse_tz, cfg.max_future_s).persist()
        try:
            counts = {(r["quality"], r["error_reason"]): r["count"]
                      for r in readings.groupBy("quality", "error_reason").count().collect()}
            latest = [row.asDict() for row in latest_per_key(readings).collect()]
        finally:
            readings.unpersist()
        result = writer.write(latest)
        invalid = {reason: n for (quality, reason), n in counts.items() if quality == "invalid"}
        log.info("q5 batch %d: %d record (%d invalid %s), %d key, ghi %d, bỏ %d cũ hơn, %.0f ms",
                 batch_id, sum(counts.values()), sum(invalid.values()), invalid or "", len(latest),
                 result.updated, result.stale, (time.monotonic() - started) * 1000)

    raw = (spark.readStream.format("kafka")
           .option("kafka.bootstrap.servers", cfg.kafka_bootstrap)
           .option("subscribe", cfg.kafka_topic)
           .option("startingOffsets", cfg.starting_offsets)
           .option("maxOffsetsPerTrigger", str(cfg.max_offsets_per_trigger))
           .option("failOnDataLoss", str(cfg.fail_on_data_loss).lower())
           .load()
           .select("value"))
    return (raw.writeStream.queryName("q5_serving")
            .foreachBatch(process)
            .option("checkpointLocation", os.path.join(cfg.checkpoint_dir, "q5_serving"))
            .trigger(processingTime=cfg.trigger_interval)
            .start())


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    import redis

    catalog_doc = load_catalog()
    cfg = config_from_env(catalog_doc)
    client = redis.Redis(host=cfg.redis_host, port=cfg.redis_port, db=cfg.redis_db,
                         password=cfg.redis_password or None, socket_timeout=10)
    client.ping()  # Redis không sẵn sàng thì dừng ngay để container khởi động lại
    spark = build_spark(cfg)
    log.info("Q5: Kafka %s '%s' (%s) → Redis %s:%d/%d, catalog %s v%s, tz %s, checkpoint %s",
             cfg.kafka_bootstrap, cfg.kafka_topic, cfg.starting_offsets, cfg.redis_host, cfg.redis_port,
             cfg.redis_db, catalog_path(), catalog_doc["catalog_version"], cfg.greenhouse_tz, cfg.checkpoint_dir)
    query = start_q5(spark, cfg, catalog_doc, RedisLatestWriter(client))

    stopping = []

    def on_signal(signum, _frame):
        log.info("Nhận tín hiệu %d, dừng query sau batch hiện tại", signum)
        stopping.append(signum)
        query.stop()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    heartbeat = pathlib.Path(cfg.heartbeat_file)
    # awaitTermination ném StreamingQueryException khi query lỗi: tiến trình thoát mã ≠ 0.
    while not query.awaitTermination(10):
        heartbeat.touch()
    spark.stop()
    return 0 if stopping else 1


if __name__ == "__main__":
    sys.exit(main())
