"""Q1 bronze: Kafka `iot.sensor.raw` → Parquet trên data lake `{LAKE_URI}/bronze/sensor_readings` (A03-02, ADR-0006).

    spark-submit --master 'local[2]' streaming/bronze_stream.py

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


def progress_line(progress: dict) -> str:
    """Một dòng log cho batch gần nhất: bao nhiêu record, mất bao lâu, đã ghi tới offset nào (không gồm offset đó)."""
    source = (progress.get("sources") or [{}])[0]
    end = source.get("endOffset")
    offsets = {}
    if isinstance(end, dict):
        for partitions in end.values():
            offsets.update(partitions)
    behind = (source.get("metrics") or {}).get("maxOffsetsBehindLatest")
    return (f"batch {progress.get('batchId')}: {progress.get('numInputRows', 0)} record, "
            f"{(progress.get('durationMs') or {}).get('triggerExecution', 0)} ms, tới offset "
            f"{', '.join(f'{p}:{offsets[p]}' for p in sorted(offsets, key=int)) or '-'}, "
            f"còn sau Kafka {behind if behind is not None else '-'}")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    catalog_doc = load_catalog()
    cfg = config_from_env(catalog_doc)
    spark = build_spark(cfg)

    from common.transforms import catalog_frame

    catalog = catalog_frame(spark, catalog_doc).cache()
    query = start_q1(spark, cfg, catalog)
    log.info("Q1 (%s, tối đa %d record/batch, trigger %s, failOnDataLoss=%s): Kafka %s '%s' → %s (checkpoint %s), "
             "catalog %s v%s, bản sao HDFS %d", cfg.starting_offsets, cfg.max_offsets_per_trigger, cfg.trigger_interval,
             cfg.fail_on_data_loss, cfg.kafka_bootstrap, cfg.kafka_topic, cfg.output_path, cfg.checkpoint_path,
             catalog_path(), catalog_doc["catalog_version"], cfg.replication)

    stopping = []

    def on_signal(signum, _frame):
        log.info("Nhận tín hiệu %d, dừng Q1 sau batch hiện tại", signum)
        stopping.append(signum)
        query.stop()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    heartbeat = pathlib.Path(cfg.heartbeat_file)
    last_batch = None
    # awaitTermination ném StreamingQueryException khi query lỗi: tiến trình thoát mã ≠ 0, container khởi động lại.
    while not query.awaitTermination(10):
        if query.isActive:
            heartbeat.touch()
        progress = query.lastProgress
        if progress and progress.get("batchId") != last_batch and progress.get("numInputRows"):
            last_batch = progress.get("batchId")
            log.info("q1 %s", progress_line(progress))
    spark.stop()
    return 0 if stopping else 1


if __name__ == "__main__":
    sys.exit(main())
