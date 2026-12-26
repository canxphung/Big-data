"""Đối chiếu Q1: bronze có đúng một dòng cho mỗi Kafka record, nguyên byte, và đo file/dung lượng thật.

    docker compose --profile pipeline run --rm --no-deps spark_bronze \\
        /opt/spark/bin/spark-submit --master 'local[2]' /opt/app/streaming/verify_q1.py --last 50000

Đọc bronze bằng `spark.read.parquet` (chỉ file đã commit trong `_spark_metadata`) với schema cố định, bỏ các ngày đã
bị retention xóa (bản ghi của chúng có thể hiện thành lỗ hổng offset), rồi:

- Theo từng partition Kafka: số dòng, offset nhỏ/lớn nhất, offset trùng (một offset nhiều dòng) và lỗ hổng (offset
  thiếu giữa nhỏ nhất và lớn nhất). Topic không compact, producer không transaction nên offset liên tục.
- So với Kafka trên `--last` offset cuối mỗi partition đã có trong bronze: record thiếu trong bronze, dòng bronze
  không có trong Kafka, và `raw_value`/key khác byte.
- Phân loại: quality/error_reason, partition sensor_type, bản tin (device_id, boot_id, message_id) xuất hiện ở nhiều
  offset (bản trùng), bản tới trễ hơn 2 phút (ingest_time − event_time).
- Lưu trữ: số file Parquet đã commit, file mồ côi (của batch lỗi, không có trong metadata), tổng byte, byte/dòng.
  Danh sách file lấy trước khi đọc metadata, và file mới hơn `RECENT_S` không bị tính là mồ côi: đó có thể là file
  của batch đang ghi.

In một JSON. Thoát 0 khi không có offset trùng, lỗ hổng, record thiếu hay khác byte.
"""
import argparse
import json
import logging
import pathlib
import re
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common import kafka_conf  # noqa: E402
from common.catalog import load_catalog  # noqa: E402
from common.transforms import EVENT_IDENTITY, bronze_schema  # noqa: E402
from streaming.bronze_stream import build_spark, config_from_env  # noqa: E402

LATE_AFTER_S = 120
RECENT_S = 120
DATE_DIR = re.compile(r"/date=(\d{4}-\d{2}-\d{2})/")
STAT_COLUMNS = ("kafka_topic", "kafka_partition", "kafka_offset", "quality", "error_reason", "sensor_type", "date",
                *EVENT_IDENTITY, "ingest_time", "event_time")


def lake_files(spark, path: str) -> dict:
    """Đếm file Parquet và byte dưới `path` qua Hadoop FileSystem (bỏ `_spark_metadata`). `files`: tên → mtime (ms)."""
    jvm = spark.sparkContext._jvm
    root = jvm.org.apache.hadoop.fs.Path(path)
    fs = root.getFileSystem(spark.sparkContext._jsc.hadoopConfiguration())
    files, data_bytes = {}, 0
    it = fs.listFiles(root, True)
    while it.hasNext():
        status = it.next()
        name = status.getPath().toString()
        if "/_spark_metadata/" in name:
            continue
        if name.endswith(".parquet"):
            files[name] = status.getModificationTime()
            data_bytes += status.getLen()
    summary = fs.getContentSummary(root)
    meta = jvm.org.apache.hadoop.fs.Path(f"{path.rstrip('/')}/_spark_metadata")
    meta_summary = fs.getContentSummary(meta) if fs.exists(meta) else None
    return {"files": files, "data_bytes": data_bytes, "directories": summary.getDirectoryCount(),
            "total_bytes": summary.getLength(),
            "metadata_files": meta_summary.getFileCount() if meta_summary else 0,
            "metadata_bytes": meta_summary.getLength() if meta_summary else 0}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--last", type=int, default=50000,
                        help="số offset cuối mỗi partition so byte với Kafka (0: bỏ qua bước so với Kafka)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    from pyspark.sql import functions as F

    catalog_doc = load_catalog()
    cfg = config_from_env(catalog_doc)
    spark = build_spark(cfg)

    listed_ms = int(time.time() * 1000)
    storage = lake_files(spark, cfg.output_path)  # trước khi đọc metadata: file đã commit nào cũng có trong danh sách
    # Retention xóa thư mục `date=` cũ nhưng `_spark_metadata` vẫn liệt kê file của chúng: đọc với schema cố định
    # (không suy từ footer) và chỉ các ngày còn trên lake (lọc partition nên Spark không mở file đã xóa).
    oldest = min((m.group(1) for m in map(DATE_DIR.search, storage["files"]) if m), default=None)
    full = spark.read.schema(bronze_schema(spark, catalog_doc)).parquet(cfg.output_path)
    if oldest is not None:
        full = full.filter(F.col("date").isNull() | (F.col("date") >= F.lit(oldest).cast("date")))
    # Chỉ cache các cột nhỏ cho thống kê. raw_value/kafka_key chiếm phần lớn dung lượng và chỉ cần cho cửa sổ --last
    # so với Kafka, nên đọc lại từ lake: cache cả bảng làm driver 1 GB hết heap khi bronze ~3 triệu dòng.
    bronze = full.withColumn("_file", F.input_file_name()).select(*STAT_COLUMNS, "_file").cache()
    rows = bronze.count()

    per_partition = {}
    for r in (bronze.groupBy("kafka_topic", "kafka_partition")
              .agg(F.count(F.lit(1)).alias("rows"), F.countDistinct("kafka_offset").alias("distinct"),
                   F.min("kafka_offset").alias("min"), F.max("kafka_offset").alias("max"))
              .orderBy("kafka_partition").collect()):
        per_partition[r["kafka_partition"]] = {
            "topic": r["kafka_topic"], "rows": r["rows"], "min_offset": r["min"], "max_offset": r["max"],
            "duplicate_offsets": r["rows"] - r["distinct"], "gaps": (r["max"] - r["min"] + 1) - r["distinct"]}

    kafka_check = None
    if args.last > 0 and per_partition:
        topic = next(iter(per_partition.values()))["topic"]
        start = {topic: {str(p): max(v["min_offset"], v["max_offset"] + 1 - args.last)
                         for p, v in per_partition.items()}}
        end = {topic: {str(p): v["max_offset"] + 1 for p, v in per_partition.items()}}
        kafka = (spark.read.format("kafka")
                 .options(**kafka_conf.options(cfg.kafka_bootstrap))
                 .option("subscribe", topic)
                 .option("startingOffsets", json.dumps(start))
                 .option("endingOffsets", json.dumps(end))
                 .option("failOnDataLoss", "false")
                 .load()
                 .select(F.col("partition").alias("kafka_partition"), F.col("offset").alias("kafka_offset"),
                         F.col("key").cast("string").alias("k_key"), F.col("value").alias("k_value")))
        window = None
        for p, v in per_partition.items():
            cond = (F.col("kafka_partition") == p) & (F.col("kafka_offset") >= start[topic][str(p)])
            window = cond if window is None else (window | cond)
        mine = full.filter(window).select("kafka_partition", "kafka_offset", "kafka_key", "raw_value")
        joined = kafka.join(mine, ["kafka_partition", "kafka_offset"], "full_outer")
        c = joined.agg(
            F.count(F.lit(1)).alias("compared"),
            F.sum(F.when(F.col("raw_value").isNull() & F.col("k_value").isNotNull(), 1).otherwise(0)).alias("missing"),
            F.sum(F.when(F.col("k_value").isNull() & F.col("raw_value").isNotNull(), 1).otherwise(0)).alias("extra"),
            F.sum(F.when(F.col("raw_value").isNotNull() & F.col("k_value").isNotNull()
                         & ((F.col("raw_value") != F.col("k_value"))
                            | ~F.col("kafka_key").eqNullSafe(F.col("k_key"))), 1).otherwise(0)).alias("mismatched"),
        ).collect()[0]
        kafka_check = {"offsets_per_partition": args.last, "compared": c["compared"], "missing_in_bronze": c["missing"],
                       "not_in_kafka": c["extra"], "bytes_or_key_mismatch": c["mismatched"]}

    quality = {f"{r['quality']}/{r['error_reason'] or '-'}": r["count"]
               for r in bronze.groupBy("quality", "error_reason").count().orderBy("quality", "error_reason").collect()}
    sensor_types = {r["sensor_type"]: r["count"] for r in bronze.groupBy("sensor_type").count().orderBy("sensor_type").collect()}
    dates = {str(r["date"]): r["count"] for r in bronze.groupBy("date").count().orderBy("date").collect()}
    dup = (bronze.filter(F.col("message_id").isNotNull()).groupBy(*EVENT_IDENTITY).count()
           .filter("count > 1").agg(F.count(F.lit(1)).alias("ids"), F.sum("count").alias("rows")).collect()[0])
    late = bronze.filter(F.col("ingest_time").cast("long") - F.col("event_time").cast("long") > LATE_AFTER_S).count()
    committed = {r["_file"] for r in bronze.select("_file").distinct().collect()}

    on_disk = storage.pop("files")
    settled = {f for f, mtime in on_disk.items() if mtime < listed_ms - RECENT_S * 1000}
    data_bytes = storage["data_bytes"]
    report = {
        "path": cfg.output_path,
        "rows": rows,
        "kafka_partitions": per_partition,
        "kafka_check": kafka_check,
        "quality": quality,
        "sensor_type_partitions": sensor_types,
        "date_partitions": dates,
        "duplicate_message_ids": {"ids": dup["ids"], "rows": dup["rows"] or 0},
        f"late_over_{LATE_AFTER_S}s": late,
        "storage": {**storage, "parquet_files": len(on_disk), "committed_files": len(committed),
                    "orphan_files": len(settled - committed), "recent_files_not_checked": len(on_disk) - len(settled),
                    "bytes_per_row": round(data_bytes / rows, 1) if rows else None,
                    "avg_file_kb": round(data_bytes / len(on_disk) / 1024, 1) if on_disk else None},
    }
    print(json.dumps(report, ensure_ascii=False, indent=1))
    spark.stop()
    bad = sum(v["duplicate_offsets"] + v["gaps"] for v in per_partition.values())
    if kafka_check:
        bad += kafka_check["missing_in_bronze"] + kafka_check["not_in_kafka"] + kafka_check["bytes_or_key_mismatch"]
    return 0 if bad == 0 and rows > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
