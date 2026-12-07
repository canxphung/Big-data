"""Ghi Kafka vào bronze trên data lake: Q1 cảm biến (A03-02, ADR-0006) và Q6 archive (A03-06, ADR-0009).

    spark-submit --master 'local[2]' streaming/bronze_stream.py

- **Q1** `iot.sensor.raw` → `{LAKE_URI}/bronze/sensor_readings`.
- **Q6** `iot.sim.ground_truth` → `bronze/ground_truth` (nhãn lỗi của simulator), và `iot.actuator.commands`,
  `iot.actuator.results`, `iot.actuator.state` → `bronze/irrigation_events` (lệnh bơm, kết quả, mọi lần đổi trạng
  thái; topic trạng thái là compacted nên Kafka không giữ lịch sử). Trigger 5 phút: lượng nhỏ, ít file hơn. Ground
  truth dừng khi offset hết retention (`failOnDataLoss`); lịch sử tưới thì không, vì topic compacted có lỗ offset
  hợp lệ.

Mỗi Kafka record đọc được ra đúng một dòng (`common.transforms.bronze_rows`): không lọc, không loại trùng, kèm
topic/partition/offset và nguyên byte value. Schema và partition theo `packages/contracts/lake.json`.

- File sink gốc của Spark: một batch chỉ được coi là ghi xong khi có trong `_spark_metadata`, nên chạy lại batch
  sau sự cố không sinh dòng trùng. Checkpoint nằm cùng lake (`{LAKE_URI}/checkpoints/q1_bronze`): checkpoint và
  `_spark_metadata` mất hay còn cùng nhau.
- Lần chạy đầu đọc từ `earliest` để lấy lại lịch sử còn trong retention của Kafka. Offset đã hết retention thì
  query dừng (`failOnDataLoss`), không im lặng bỏ bản ghi.
- Trigger 60 s và gom theo partition trước khi ghi: mỗi batch một file cho mỗi (date, sensor_type), tránh mỗi task
  Kafka sinh một file nhỏ.

Chạy thành ứng dụng Spark riêng (service `spark_bronze`), không chung với Q2–Q5: lake hỏng không làm dừng phần phục
vụ, và Q1 không tranh nhịp 5 s của các query kia.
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
from common.lake import DEFAULT_LAKE_URI  # noqa: E402
from streaming.pipeline_metrics import PipelineMetrics  # noqa: E402

log = logging.getLogger("bronze_stream")

QUERY_NAME = "q1_bronze"


@dataclass(frozen=True)
class BronzeConfig:
    kafka_bootstrap: str
    kafka_topic: str
    starting_offsets: str
    max_offsets_per_trigger: int
    fail_on_data_loss: bool
    trigger_interval: str
    lake_uri: str
    replication: int
    greenhouse_tz: str
    max_future_s: int
    shuffle_partitions: int
    heartbeat_file: str
    q6_enabled: bool = True
    q6_trigger_interval: str = "5 minutes"
    ground_truth_topic: str = "iot.sim.ground_truth"
    command_topic: str = "iot.actuator.commands"
    result_topic: str = "iot.actuator.results"
    state_topic: str = "iot.actuator.state"
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: str = ""

    def lake_path(self, dataset: str) -> str:
        return f"{self.lake_uri.rstrip('/')}/{dataset}"

    def checkpoint_for(self, query: str) -> str:
        return f"{self.lake_uri.rstrip('/')}/checkpoints/{query}"

    @property
    def output_path(self) -> str:
        return f"{self.lake_uri.rstrip('/')}/bronze/sensor_readings"

    @property
    def checkpoint_path(self) -> str:
        return f"{self.lake_uri.rstrip('/')}/checkpoints/{QUERY_NAME}"


def config_from_env(catalog: dict, env: Mapping[str, str] = os.environ) -> BronzeConfig:
    def get(name: str, default: str) -> str:
        value = env.get(name)
        return default if value is None or value == "" else value

    starting = get("Q1_STARTING_OFFSETS", "earliest")
    if starting not in ("earliest", "latest"):
        raise ValueError("Q1_STARTING_OFFSETS phải là latest hoặc earliest")
    replication = int(get("LAKE_REPLICATION", "1"))
    if replication < 1:
        raise ValueError("LAKE_REPLICATION phải ≥ 1")
    return BronzeConfig(
        kafka_bootstrap=get("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"),
        kafka_topic=get("KAFKA_SENSOR_TOPIC", "iot.sensor.raw"),
        starting_offsets=starting,
        # Đọc bù lịch sử: batch lớn cho file lớn, vẫn đủ nhỏ cho driver 1 GB.
        max_offsets_per_trigger=int(get("Q1_MAX_OFFSETS_PER_TRIGGER", "200000")),
        # Bronze là lịch sử: offset hết retention là mất dữ liệu thật, phải dừng để người vận hành biết.
        fail_on_data_loss=get("Q1_FAIL_ON_DATA_LOSS", "true").lower() in ("1", "true", "yes", "on"),
        trigger_interval=get("Q1_TRIGGER_INTERVAL", "60 seconds"),
        lake_uri=get("LAKE_URI", DEFAULT_LAKE_URI),
        replication=replication,
        greenhouse_tz=get("GREENHOUSE_TZ", catalog["topology"]["timezone"]),
        max_future_s=int(get("MAX_FUTURE_S", "60")),
        shuffle_partitions=int(get("SPARK_SHUFFLE_PARTITIONS", "4")),
        heartbeat_file=get("HEARTBEAT_FILE", "/tmp/spark-bronze.heartbeat"),
        q6_enabled=get("Q6_ENABLED", "true").lower() in ("1", "true", "yes", "on"),
        q6_trigger_interval=get("Q6_TRIGGER_INTERVAL", "5 minutes"),
        ground_truth_topic=get("KAFKA_GROUND_TRUTH_TOPIC", "iot.sim.ground_truth"),
        command_topic=get("KAFKA_COMMAND_TOPIC", "iot.actuator.commands"),
        result_topic=get("KAFKA_RESULT_TOPIC", "iot.actuator.results"),
        state_topic=get("KAFKA_STATE_TOPIC", "iot.actuator.state"),
        redis_host=get("REDIS_HOST", "redis"),
        redis_port=int(get("REDIS_PORT", "6379")),
        redis_db=int(get("REDIS_DB", "0")),
        redis_password=env.get("REDIS_PASSWORD", ""),
    )


def build_spark(cfg: BronzeConfig):
    from pyspark.sql import SparkSession

    spark = (SparkSession.builder.appName("greenhouse-bronze")
             .config("spark.sql.session.timeZone", "UTC")
             .config("spark.sql.shuffle.partitions", str(cfg.shuffle_partitions))
             .config("spark.sql.streaming.stopGracefullyOnShutdown", "true")
             # Client HDFS tự chọn số bản sao khi tạo file (mặc định 3): một datanode thì phải là 1.
             .config("spark.hadoop.dfs.replication", str(cfg.replication))
             .config("spark.sql.parquet.compression.codec", "snappy")
             .config("spark.scheduler.mode", "FAIR")
             .getOrCreate())
    spark.sparkContext.setLogLevel("WARN")
    return spark


def start_q1(spark, cfg: BronzeConfig, catalog):
    from common.transforms import BRONZE_COLUMNS, BRONZE_PARTITIONS, bronze_rows

    kafka = (spark.readStream.format("kafka")
             .option("kafka.bootstrap.servers", cfg.kafka_bootstrap)
             .option("subscribe", cfg.kafka_topic)
             .option("startingOffsets", cfg.starting_offsets)
             .option("maxOffsetsPerTrigger", str(cfg.max_offsets_per_trigger))
             .option("failOnDataLoss", str(cfg.fail_on_data_loss).lower())
             .load())
    rows = bronze_rows(kafka, catalog, cfg.greenhouse_tz, cfg.max_future_s).select(*BRONZE_COLUMNS)
    return (rows.repartition(*BRONZE_PARTITIONS)
            .writeStream.queryName(QUERY_NAME)
            .format("parquet")
            .partitionBy(*BRONZE_PARTITIONS)
            .outputMode("append")
            .option("path", cfg.output_path)
            .option("checkpointLocation", cfg.checkpoint_path)
            .trigger(processingTime=cfg.trigger_interval)
            .start())


def start_q6(spark, cfg: BronzeConfig):
    """Hai query archive: ground truth và lịch sử tưới. Mỗi query một checkpoint, một thư mục output."""
    from common.transforms import (GROUND_TRUTH_COLUMNS, IRRIGATION_COLUMNS, IRRIGATION_PARTITIONS,
                                   ground_truth_rows, irrigation_rows)

    def source(topics, fail_on_data_loss):
        return (spark.readStream.format("kafka")
                .option("kafka.bootstrap.servers", cfg.kafka_bootstrap)
                .option("subscribe", ",".join(topics))
                .option("startingOffsets", "earliest")
                .option("maxOffsetsPerTrigger", str(cfg.max_offsets_per_trigger))
                .option("failOnDataLoss", str(fail_on_data_loss).lower())
                .load())

    def sink(rows, name, dataset, partitions):
        return (rows.repartition(*partitions).writeStream.queryName(name)
                .format("parquet").partitionBy(*partitions).outputMode("append")
                .option("path", cfg.lake_path(dataset))
                .option("checkpointLocation", cfg.checkpoint_for(name))
                .trigger(processingTime=cfg.q6_trigger_interval)
                .start())

    truth = ground_truth_rows(source([cfg.ground_truth_topic], True)).select(*GROUND_TRUTH_COLUMNS)
    kinds = {cfg.command_topic: "command", cfg.result_topic: "result", cfg.state_topic: "state"}
    irrigation = irrigation_rows(source(list(kinds), False), kinds).select(*IRRIGATION_COLUMNS)
    return [sink(truth, "q6_ground_truth", "bronze/ground_truth", ("date",)),
            sink(irrigation, "q6_irrigation_events", "bronze/irrigation_events", IRRIGATION_PARTITIONS)]


def progress_line(progress: dict) -> str:
    """Một dòng log cho batch gần nhất: bao nhiêu record, mất bao lâu, đã ghi tới offset nào (không gồm offset đó).
    Nguồn nhiều topic thì offset ghi kèm tên topic."""
    source = (progress.get("sources") or [{}])[0]
    end = source.get("endOffset")
    parts = []
    if isinstance(end, dict):
        for topic in sorted(end):
            prefix = f"{topic}:" if len(end) > 1 else ""
            parts += [f"{prefix}{p}:{end[topic][p]}" for p in sorted(end[topic], key=int)]
    behind = (source.get("metrics") or {}).get("maxOffsetsBehindLatest")
    return (f"batch {progress.get('batchId')}: {progress.get('numInputRows', 0)} record, "
            f"{(progress.get('durationMs') or {}).get('triggerExecution', 0)} ms, tới offset "
            f"{', '.join(parts) or '-'}, "
            f"còn sau Kafka {behind if behind is not None else '-'}")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    catalog_doc = load_catalog()
    cfg = config_from_env(catalog_doc)
    spark = build_spark(cfg)

    from common.transforms import catalog_frame

    catalog = catalog_frame(spark, catalog_doc).cache()
    import redis

    redis_client = redis.Redis(host=cfg.redis_host, port=cfg.redis_port, db=cfg.redis_db,
                               password=cfg.redis_password or None, socket_timeout=10)
    metrics = PipelineMetrics()
    queries = [start_q1(spark, cfg, catalog)]
    log.info("Q1 (%s, tối đa %d record/batch, trigger %s, failOnDataLoss=%s): Kafka %s '%s' → %s (checkpoint %s), "
             "catalog %s v%s, bản sao HDFS %d", cfg.starting_offsets, cfg.max_offsets_per_trigger, cfg.trigger_interval,
             cfg.fail_on_data_loss, cfg.kafka_bootstrap, cfg.kafka_topic, cfg.output_path, cfg.checkpoint_path,
             catalog_path(), catalog_doc["catalog_version"], cfg.replication)
    if cfg.q6_enabled:
        queries += start_q6(spark, cfg)
        log.info("Q6 (earliest, trigger %s): '%s' → %s; '%s', '%s', '%s' → %s", cfg.q6_trigger_interval,
                 cfg.ground_truth_topic, cfg.lake_path("bronze/ground_truth"), cfg.command_topic, cfg.result_topic,
                 cfg.state_topic, cfg.lake_path("bronze/irrigation_events"))

    stopping = []

    def on_signal(signum, _frame):
        log.info("Nhận tín hiệu %d, dừng query sau batch hiện tại", signum)
        stopping.append(signum)
        for query in queries:
            query.stop()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    heartbeat = pathlib.Path(cfg.heartbeat_file)
    last_batch = {}
    # awaitAnyTermination ném StreamingQueryException khi một query lỗi: tiến trình thoát mã ≠ 0, container khởi động lại.
    while not spark.streams.awaitAnyTermination(10):
        if all(query.isActive for query in queries):
            heartbeat.touch()
        metrics.publish(redis_client, queries, queries_only=True)
        for query in queries:
            progress = query.lastProgress
            if progress and progress.get("batchId") != last_batch.get(query.name) and progress.get("numInputRows"):
                last_batch[query.name] = progress.get("batchId")
                log.info("%s %s", query.name, progress_line(progress))
    for query in queries:  # một query dừng (không lỗi): dừng nốt phần còn lại rồi thoát
        query.stop()
    spark.stop()
    return 0 if stopping else 1


if __name__ == "__main__":
    sys.exit(main())
