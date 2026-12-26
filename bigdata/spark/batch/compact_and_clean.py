"""B0 — bronze → silver (A06-02, ADR-0007): chỉ bản valid, mỗi bản tin một dòng, ít file.

    spark-submit --master 'local[2]' batch/compact_and_clean.py [--date YYYY-MM-DD|today|yesterday ...] [--force]

`--date` là ngày UTC (partition `date` của bronze). Không có `--date`: các ngày [hôm nay − B0_LOOKBACK_DAYS, hôm nay],
để bản ghi tới trễ của vài ngày gần đây được đưa vào silver. Với mỗi ngày D:

1. Lấy danh sách file bronze đã commit của `date=D` (theo `_spark_metadata`). Bronze chỉ thêm file khi có bản ghi
   mới, kể cả bản tới trễ, nên tập tên file không đổi so với manifest lần trước nghĩa là silver của D vẫn đúng: bỏ
   qua (trừ khi `--force`).
2. Đọc bronze `date=D`, giữ bản `quality = valid`; mỗi bản tin (`EVENT_IDENTITY`: device_id, boot_id, message_id) giữ
   lần nhận đầu tiên theo (kafka_timestamp, kafka_partition, kafka_offset), `copies` = số dòng bronze cùng định danh.
   Hai thiết bị dùng chung message_id là hai bản tin khác nhau. Bản valid luôn có event_time dùng được, nên mọi bản sao
   của một bản tin nằm cùng một ngày: loại trùng trong ngày là loại trùng toàn phần.
3. Ghi silver bằng ghi đè động: chỉ thay các partition `(date=D, greenhouse_id)`, mỗi partition một file, sắp theo
   zone, cảm biến, event_time. Chạy lại cùng bronze cho cùng kết quả.
4. Ghi manifest `silver/_manifests/sensor_readings/date=D.json`: số bản đọc, invalid theo lý do, bản trùng đã bỏ,
   bản tin trùng định danh mà nội dung khác (`conflicting_message_ids`), số dòng/file/byte silver, chữ ký bronze.
5. Xóa file mồ côi của bronze `date=D`: file Parquet không có trong `_spark_metadata` (của batch Q1 chết giữa lúc
   ghi; Spark không đọc chúng) và cũ hơn `B0_ORPHAN_MIN_AGE_S` (mặc định 1 giờ, xa hơn mọi batch đang chạy).

`--result-file`: ghi kết quả (ngày nào đã ghi lại) cho scheduler biết B1 cần tính lại ngày nào.
"""
import argparse
import hashlib
import json
import logging
import os
import pathlib
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Iterable, List, Mapping, Optional, Set

if __package__ in (None, ""):  # chạy bằng spark-submit đường dẫn file
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

log = logging.getLogger("compact_and_clean")

# Cột của silver/sensor_readings, đúng thứ tự trong packages/contracts/lake.json; hai cột cuối là partition.
SILVER_COLUMNS = ("message_id", "device_id", "zone_id", "scope", "sensor_type", "event_time", "value", "unit", "status",
                  "seq", "boot_id", "source", "dataset_id", "ingest_time", "kafka_topic", "kafka_partition",
                  "kafka_offset", "copies", "date", "greenhouse_id")
SILVER_PARTITIONS = ("date", "greenhouse_id")
# Cột bronze cần đọc (Parquet chỉ đọc các cột này, không đọc raw_value).
_KEPT = ("message_id", "device_id", "greenhouse_id", "zone_id", "scope", "sensor_type", "event_time", "value", "unit",
         "status", "seq", "boot_id", "source", "dataset_id", "ingest_time", "kafka_topic", "kafka_partition",
         "kafka_offset")


# --- Phần thuần Python (test không cần Spark) ------------------------------------------------------

def default_dates(today_utc: date, lookback_days: int) -> List[date]:
    if lookback_days < 0:
        raise ValueError("B0_LOOKBACK_DAYS phải ≥ 0")
    return [today_utc - timedelta(days=n) for n in range(lookback_days, -1, -1)]


def parse_date(value: str, today_utc: date) -> date:
    if value == "today":
        return today_utc
    if value == "yesterday":
        return today_utc - timedelta(days=1)
    return date.fromisoformat(value)


def bronze_signature(files: Iterable[str]) -> Dict[str, object]:
    """Chữ ký của tập file bronze một ngày: số file và sha256 của tên file đã sắp (tên có UUID, không bao giờ lặp)."""
    names = sorted(name.rsplit("/", 1)[-1] for name in files)
    return {"files": len(names), "sha256": hashlib.sha256("\n".join(names).encode()).hexdigest()}


def partition_of(path: str, day: date) -> bool:
    return f"/date={day.isoformat()}/" in path


def orphans(listed: Mapping[str, int], committed: Set[str], now_ms: int, min_age_s: int) -> List[str]:
    """File có trên đĩa mà không có trong metadata, và đủ cũ để chắc không thuộc batch đang ghi."""
    cutoff = now_ms - min_age_s * 1000
    return sorted(path for path, mtime in listed.items() if path not in committed and mtime < cutoff)


# --- Spark -------------------------------------------------------------------------------------------

def silver_frame(bronze, greenhouse_scope_key: str):
    """Bronze (một hay nhiều ngày) → (silver theo SILVER_COLUMNS, thêm cột `variants`: số nội dung khác nhau của cùng
    bản tin). Chỉ bản valid; mỗi (date, *EVENT_IDENTITY) giữ lần nhận đầu tiên."""
    from pyspark.sql import functions as F

    from common.transforms import EVENT_IDENTITY

    valid = bronze.filter(F.col("quality") == "valid")
    order = F.struct("kafka_timestamp", "kafka_partition", "kafka_offset")
    kept = F.min_by(F.struct(*_KEPT), order)
    grouped = (valid.groupBy("date", *EVENT_IDENTITY)
               .agg(kept.alias("r"), F.count(F.lit(1)).cast("int").alias("copies"),
                    F.countDistinct(F.struct("event_time", "value")).alias("variants")))
    r = lambda name: F.col(f"r.{name}")  # noqa: E731
    return grouped.select(
        "message_id", "device_id",
        F.coalesce(r("zone_id"), F.lit(greenhouse_scope_key)).alias("zone_id"),
        *[r(c).alias(c) for c in ("scope", "sensor_type", "event_time", "value", "unit", "status", "seq")], "boot_id",
        F.coalesce(r("source"), F.lit("device")).alias("source"),
        *[r(c).alias(c) for c in ("dataset_id", "ingest_time", "kafka_topic", "kafka_partition", "kafka_offset")],
        "copies", "date", r("greenhouse_id").alias("greenhouse_id"), "variants")


def write_silver(silver, path: str) -> None:
    """Ghi đè động: chỉ partition (date, greenhouse_id) có trong `silver` bị thay. Mỗi partition một file."""
    (silver.select(*SILVER_COLUMNS)
     .repartition(*SILVER_PARTITIONS)
     .sortWithinPartitions("zone_id", "sensor_type", "event_time")
     .write.mode("overwrite")
     .option("partitionOverwriteMode", "dynamic")
     .partitionBy(*SILVER_PARTITIONS)
     .parquet(path))


def read_bronze(spark, bronze: str):
    """Bronze với schema cố định (`bronze_schema`): file của partition đã bị retention xóa vẫn nằm trong
    `_spark_metadata`, nên không được để Spark suy schema từ footer. Người gọi lọc theo `date`."""
    from common.transforms import bronze_schema

    return spark.read.schema(bronze_schema(spark)).parquet(bronze)


def committed_bronze(spark, bronze: str) -> Set[str]:
    """File bronze đã commit (theo `_spark_metadata`), đường dẫn đầy đủ; có thể gồm file đã bị retention xóa."""
    from common import lake

    if not lake.exists(spark, bronze):
        return set()
    return set(read_bronze(spark, bronze).inputFiles())


def run_date(spark, uri: str, day: date, committed: Set[str], scope_key: str, force: bool, orphan_min_age_s: int,
             lake_version: str) -> Dict[str, object]:
    from pyspark.sql import functions as F

    from common import lake

    started = time.monotonic()
    bronze, silver = lake.bronze_path(uri), lake.silver_path(uri)
    files = sorted(f for f in committed if partition_of(f, day))
    signature = bronze_signature(files)
    result: Dict[str, object] = {"date": day.isoformat(), "bronze_files": signature["files"]}

    removed = []
    if orphan_min_age_s >= 0:
        listed = lake.list_files(spark, f"{bronze}/date={day.isoformat()}")
        for path in orphans(listed, committed, int(time.time() * 1000), orphan_min_age_s):
            if lake.delete(spark, path):
                removed.append(path)
    result["orphans_removed"] = len(removed)

    if not files:
        result["status"] = "empty"
        return result
    manifest_path = lake.silver_manifest_path(uri, day.isoformat())
    previous = lake.read_text(spark, manifest_path)
    if previous and not force and json.loads(previous).get("bronze", {}).get("signature") == signature:
        result["status"] = "unchanged"
        return result

    rows = (read_bronze(spark, bronze).filter(F.col("date") == F.lit(day))
            .select("date", "quality", "error_reason", "kafka_timestamp", *_KEPT).persist())
    try:
        quality = {f"{r['quality']}/{r['error_reason'] or '-'}": r["count"]
                   for r in rows.groupBy("quality", "error_reason").count().collect()}
        frame = silver_frame(rows, scope_key).persist()
        try:
            s = frame.agg(F.count(F.lit(1)).alias("rows"), F.sum("copies").alias("valid_rows"),
                          F.sum(F.when(F.col("variants") > 1, 1).otherwise(0)).alias("conflicts"),
                          F.countDistinct("greenhouse_id").alias("greenhouses")).first().asDict()
            write_silver(frame, silver)
        finally:
            frame.unpersist()
    finally:
        rows.unpersist()

    written = lake.size_of(spark, f"{silver}/date={day.isoformat()}")
    manifest = {
        "dataset": "silver/sensor_readings", "lake_contract": lake_version, "date": day.isoformat(),
        "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "bronze": {"signature": signature, "rows": sum(quality.values()), "quality": dict(sorted(quality.items()))},
        "dedup": {"valid_rows": s["valid_rows"] or 0, "removed": (s["valid_rows"] or 0) - s["rows"],
                  "conflicting_message_ids": s["conflicts"] or 0},
        "silver": {"rows": s["rows"], "greenhouses": s["greenhouses"], "files": written["files"],
                   "bytes": written["bytes"]},
        "orphans_removed": ["/".join(p.rsplit("/", 3)[-3:]) for p in removed],
        "duration_s": round(time.monotonic() - started, 1),
    }
    lake.write_text(spark, manifest_path, json.dumps(manifest, ensure_ascii=False, indent=1))
    result.update(status="written", rows=s["rows"], removed_duplicates=manifest["dedup"]["removed"],
                  invalid=sum(v for k, v in quality.items() if k.startswith("invalid/")), files=written["files"],
                  bytes=written["bytes"], conflicts=manifest["dedup"]["conflicting_message_ids"],
                  duration_s=manifest["duration_s"])
    return result


def build_spark(app: str = "greenhouse-b0-compact"):
    from pyspark.sql import SparkSession

    from common import lake

    builder = (SparkSession.builder.appName(app)
               .config("spark.sql.session.timeZone", "UTC")
               .config("spark.sql.shuffle.partitions", os.environ.get("SPARK_SHUFFLE_PARTITIONS", "4"))
               .config("spark.hadoop.dfs.replication", os.environ.get("LAKE_REPLICATION", "1"))
               .config("spark.sql.parquet.compression.codec", "snappy"))
    spark = lake.configure(builder).getOrCreate()
    spark.sparkContext.setLogLevel("WARN")
    return spark


def main(argv: Optional[Iterable[str]] = None) -> int:
    from common import lake
    from common.catalog import load_catalog

    parser = argparse.ArgumentParser(description="B0 bronze → silver")
    parser.add_argument("--date", action="append", default=[],
                        help="ngày UTC: YYYY-MM-DD, today hoặc yesterday; lặp lại được. Mặc định: B0_LOOKBACK_DAYS ngày gần nhất")
    parser.add_argument("--force", action="store_true", help="ghi lại cả ngày có bronze không đổi")
    parser.add_argument("--result-file", help="ghi kết quả JSON (cho scheduler)")
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    catalog = load_catalog()
    contract = lake.load_contract()
    today = datetime.now(timezone.utc).date()
    lookback = int(os.environ.get("B0_LOOKBACK_DAYS", "2"))
    days = sorted({parse_date(v, today) for v in args.date}) if args.date else default_dates(today, lookback)
    orphan_min_age_s = int(os.environ.get("B0_ORPHAN_MIN_AGE_S", "3600"))
    uri = lake.lake_uri()
    scope_key = catalog["topology"]["greenhouse_scope_key"]

    spark = build_spark()
    results = []
    try:
        committed = committed_bronze(spark, lake.bronze_path(uri))
        for day in days:
            r = run_date(spark, uri, day, committed, scope_key, args.force, orphan_min_age_s, contract["version"])
            results.append(r)
            if r["status"] == "written":
                log.info("B0 %s: %d file bronze → silver %d dòng (bỏ %d bản trùng, %d invalid, %d message_id trùng "
                         "khác nội dung), %d file %.1f MB, xóa %d file mồ côi, %.1f s", r["date"], r["bronze_files"],
                         r["rows"], r["removed_duplicates"], r["invalid"], r["conflicts"], r["files"],
                         r["bytes"] / 1e6, r["orphans_removed"], r["duration_s"])
            else:
                log.info("B0 %s: %s (%d file bronze), xóa %d file mồ côi", r["date"],
                         "bronze không đổi, bỏ qua" if r["status"] == "unchanged" else "không có bronze",
                         r["bronze_files"], r["orphans_removed"])
    finally:
        spark.stop()
    if args.result_file:
        changed = [r["date"] for r in results if r["status"] == "written"]
        pathlib.Path(args.result_file).write_text(json.dumps({"changed": changed, "results": results}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
