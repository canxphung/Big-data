"""Nạp một lượt backfill (A06-01, ADR-0011): Kafka `backfill.{run_id}.*` → `{LAKE_URI}/backfills/{run_id}/`.

    spark-submit --master 'local[2]' batch/backfill_ingest.py --run-id bf-1d

Job có điểm dừng, đọc hết lượt rồi thoát; tách khỏi realtime (không checkpoint, không ghi `iot.*`, Redis, Cassandra):

1. Manifest của bên sinh (`mqtt_bridge.backfill`): bản cuối của topic manifest. Không có thì lượt chưa sinh xong,
   dừng với mã 2.
2. Đọc topic cảm biến và ground truth từ earliest tới latest. Mỗi partition phải bắt đầu ở offset 0 và có đúng số bản
   manifest ghi: thiếu là Kafka đã xóa theo retention, thừa là có người ghi thêm vào topic.
3. Bronze: cùng `bronze_rows`/`ground_truth_rows` với Q1/Q6, ghi đè thư mục của lượt (lượt không đổi sau khi sinh,
   nạp lại cho cùng kết quả). Không shuffle `raw_value`: Kafka source chia theo khoảng offset (`minPartitions`).
4. Silver: B0 (`compact_and_clean.run_date`) cho mọi ngày UTC của lượt, cùng luật với realtime.
5. Đối chiếu với manifest: số dòng bronze, invalid theo lý do (malformed, spike vượt khoảng), nhãn, số dòng silver
   từng ngày, bản trùng đã bỏ, `dataset_id` và `ingest_channel`.
6. Ghi `{root}/_manifest.json` (manifest bên sinh + kết quả nạp + từng kiểm tra). Thoát 0 khi mọi kiểm tra đạt.

B1 không chạy cho backfill: B1 ghi bảng phục vụ `iot.sensor_daily_stats` và sẽ đè số liệu live. B2 chạy riêng:
`correlation_anomaly.py --backfill RUN_ID`.
"""
import argparse
import json
import logging
import math
import os
import pathlib
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Mapping, Optional

if __package__ in (None, ""):  # chạy bằng spark-submit đường dẫn file
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

log = logging.getLogger("backfill_ingest")

RECORDS_PER_TASK = 400_000


def topics(run_id: str) -> Dict[str, str]:
    """Cùng quy ước với greenhouse_sim.backfill.topics (lake.json, mục backfills/{run_id})."""
    return {"sensor": f"backfill.{run_id}.sensor.raw", "ground_truth": f"backfill.{run_id}.sim.ground_truth",
            "manifest": f"backfill.{run_id}.manifest"}


def utc_dates(start_iso: str, end_iso: str) -> List[str]:
    start = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
    end = datetime.fromisoformat(end_iso.replace("Z", "+00:00")) - timedelta(microseconds=1)
    days, current = [], start.date()
    while current <= end.date():
        days.append(current.isoformat())
        current += timedelta(days=1)
    return days


def check(name: str, expected, actual) -> Dict[str, object]:
    return {"name": name, "expected": expected, "actual": actual, "ok": expected == actual}


def offset_checks(observed: Mapping[str, Mapping[int, Mapping[str, int]]], manifest: dict) -> List[Dict[str, object]]:
    """`observed`: kind → partition → {records, first, last} đọc từ Kafka."""
    out = []
    for kind in ("sensor", "ground_truth"):
        expected = {int(p): {"records": v["records"], "first": 0, "last": v["last_offset"]}
                    for p, v in manifest["kafka"][kind]["partitions"].items()}
        actual = {int(p): dict(v) for p, v in observed.get(kind, {}).items()}
        out.append(check(f"kafka_offsets_{kind}", expected, actual))
    return out


def count_checks(manifest: dict, bronze: dict, ground_truth: dict, silver: dict) -> List[Dict[str, object]]:
    c = manifest["counts"]
    dates = sorted(set(c["expected_silver_by_date"]) | set(silver["rows_by_date"]))
    return [
        check("bronze_rows", c["sensor_records"], bronze["rows"]),
        check("bronze_invalid_by_reason", c["invalid_expected"], bronze["invalid_by_reason"]),
        check("ground_truth_rows", c["ground_truth_records"], ground_truth["rows"]),
        check("ground_truth_invalid", 0, ground_truth["invalid"]),
        check("silver_rows_by_date", {d: c["expected_silver_by_date"].get(d, 0) for d in dates},
              {d: silver["rows_by_date"].get(d, 0) for d in dates}),
        check("duplicates_removed", c["duplicate_copies"], silver["duplicates_removed"]),
        check("dataset_id", [manifest["dataset_id"]], bronze["dataset_ids"]),
        check("ingest_channel", ["backfill"], bronze["ingest_channels"]),
    ]


# --- Spark -------------------------------------------------------------------------------------------

def kafka_frame(spark, bootstrap: str, topic: str, min_partitions: int = 1):
    from common import kafka_conf

    return (spark.read.format("kafka").options(**kafka_conf.options(bootstrap))
            .option("subscribe", topic).option("startingOffsets", "earliest").option("endingOffsets", "latest")
            .option("minPartitions", str(max(1, min_partitions))).option("failOnDataLoss", "true").load())


def read_manifest(spark, bootstrap: str, topic: str) -> Optional[dict]:
    from pyspark.sql import functions as F

    rows = kafka_frame(spark, bootstrap, topic).orderBy(F.col("offset").desc()).limit(1).collect()
    return json.loads(rows[0]["value"].decode("utf-8")) if rows else None


def observed_offsets(rows) -> Dict[int, Dict[str, int]]:
    """Theo partition: số dòng, offset đầu/cuối, đọc từ cột kafka_* của bronze đã ghi (mỗi record một dòng), để không
    đọc lại cả topic từ Kafka."""
    from pyspark.sql import functions as F

    return {r["kafka_partition"]: {"records": r["records"], "first": r["first"], "last": r["last"]}
            for r in rows.groupBy("kafka_partition").agg(F.count(F.lit(1)).alias("records"),
                                                         F.min("kafka_offset").alias("first"),
                                                         F.max("kafka_offset").alias("last")).collect()}


def ingest(spark, sensor_kafka, ground_truth_kafka, manifest: dict, root: str, catalog: dict,
           lake_version: str) -> dict:
    """Bronze + silver của một lượt và các kiểm tra. `*_kafka`: DataFrame cột nguồn Kafka của Spark."""
    from pyspark.sql import functions as F

    from batch.compact_and_clean import committed_bronze, run_date
    from common import lake
    from common.transforms import (BRONZE_COLUMNS, BRONZE_PARTITIONS, GROUND_TRUTH_COLUMNS, bronze_rows,
                                   catalog_frame, ground_truth_rows)

    timings: Dict[str, float] = {}
    t = time.monotonic()
    tz = catalog["topology"]["timezone"]
    bronze_path = lake.bronze_path(root)
    (bronze_rows(sensor_kafka, catalog_frame(spark, catalog), tz).select(*BRONZE_COLUMNS)
     .write.mode("overwrite").partitionBy(*BRONZE_PARTITIONS).parquet(bronze_path))
    gt_path = f"{root}/bronze/ground_truth"
    ground_truth_rows(ground_truth_kafka).select(*GROUND_TRUTH_COLUMNS).write.mode("overwrite").partitionBy(
        "date").parquet(gt_path)
    timings["bronze"] = round(time.monotonic() - t, 1)

    written = spark.read.parquet(bronze_path)
    quality = {f"{r['quality']}/{r['error_reason'] or '-'}": r["count"]
               for r in written.groupBy("quality", "error_reason").count().collect()}
    bronze = {
        "rows": sum(quality.values()), "quality": dict(sorted(quality.items())),
        "invalid_by_reason": dict(sorted((k.split("/", 1)[1], v) for k, v in quality.items()
                                         if k.startswith("invalid/"))),
        "dataset_ids": sorted({r[0] for r in written.filter("quality = 'valid'").select("dataset_id").distinct()
                              .collect()}, key=str),
        "ingest_channels": sorted({r[0] for r in written.select("ingest_channel").distinct().collect()}, key=str),
        "files": lake.size_of(spark, bronze_path)}
    gt = spark.read.parquet(gt_path)
    ground_truth = {"rows": gt.count(), "invalid": gt.filter("quality != 'valid'").count(),
                    "files": lake.size_of(spark, gt_path)}
    offsets = {"sensor": observed_offsets(written), "ground_truth": observed_offsets(gt)}
    checks = offset_checks(offsets, manifest)

    t = time.monotonic()
    committed = committed_bronze(spark, bronze_path)
    scope_key = catalog["topology"]["greenhouse_scope_key"]
    results = [run_date(spark, root, datetime.fromisoformat(d).date(), committed, scope_key, True, -1, lake_version)
               for d in utc_dates(manifest["start"], manifest["end"])]
    timings["silver"] = round(time.monotonic() - t, 1)
    silver = {"rows_by_date": {r["date"]: r.get("rows", 0) for r in results if r["status"] == "written"},
              "duplicates_removed": sum(r.get("removed_duplicates", 0) for r in results),
              "files": lake.size_of(spark, lake.silver_path(root)), "dates": results}
    silver["rows"] = sum(silver["rows_by_date"].values())
    checks += count_checks(manifest, bronze, ground_truth, silver)
    return {"kafka": offsets, "bronze": bronze, "ground_truth": ground_truth, "silver": silver, "checks": checks,
            "ok": all(c["ok"] for c in checks), "timings_s": timings}


def build_spark(app: str = "greenhouse-backfill-ingest"):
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


def main(argv=None) -> int:
    from common import lake
    from common.catalog import load_catalog

    parser = argparse.ArgumentParser(description="Nạp một lượt backfill từ Kafka vào lake")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--bootstrap", default=os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    catalog = load_catalog()
    contract = lake.load_contract()
    root = lake.backfill_root(lake.lake_uri(), args.run_id)
    names = topics(args.run_id)
    spark = build_spark()
    started = time.monotonic()
    try:
        manifest = read_manifest(spark, args.bootstrap, names["manifest"])
        if manifest is None:
            log.error("Không có manifest ở %s: lượt %s chưa sinh xong (hoặc sai run_id)", names["manifest"],
                      args.run_id)
            return 2
        sensor_records = manifest["counts"]["sensor_records"]
        sensor = kafka_frame(spark, args.bootstrap, names["sensor"], math.ceil(sensor_records / RECORDS_PER_TASK))
        result = ingest(spark, sensor, kafka_frame(spark, args.bootstrap, names["ground_truth"]), manifest, root,
                        catalog, contract["version"])
        report = {"dataset": f"backfills/{args.run_id}", "lake_contract": contract["version"], "root": root,
                  "ingested_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                  "generator": manifest, **result, "duration_s": round(time.monotonic() - started, 1)}
        lake.write_text(spark, f"{root}/_manifest.json", json.dumps(report, ensure_ascii=False, indent=1,
                                                                     default=str))
    finally:
        spark.stop()
    for c in report["checks"]:
        (log.info if c["ok"] else log.error)("%s %s: kỳ vọng %s, thực tế %s", "ĐẠT" if c["ok"] else "LỆCH", c["name"],
                                             c["expected"], c["actual"])
    b, s = report["bronze"], report["silver"]
    log.info("backfill %s: %d dòng bronze (%d file, %.1f MB), %d nhãn, silver %d dòng / %d ngày (%d file, %.1f MB), "
             "%.0f s → %s/_manifest.json", args.run_id, b["rows"], b["files"]["files"], b["files"]["bytes"] / 1e6,
             report["ground_truth"]["rows"], s["rows"], len(s["rows_by_date"]), s["files"]["files"],
             s["files"]["bytes"] / 1e6, report["duration_s"], root)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
