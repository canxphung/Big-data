"""Đối chiếu Q6: bronze/ground_truth và bronze/irrigation_events đủ mọi Kafka record, và nhãn ground truth khớp dữ
liệu cảm biến trong bronze.

    docker compose --profile pipeline run --rm --no-deps spark_bronze \\
        /opt/spark/bin/spark-submit --master 'local[2]' /opt/app/streaming/verify_q6.py

1. Với mỗi dataset: theo (topic, partition), offset trùng; so với Kafka trên cả khoảng offset đã có trong bronze
   (record thiếu, dòng thừa, khác byte). Topic compacted (`iot.actuator.state`) có lỗ offset hợp lệ nên không tính
   lỗ hổng, chỉ so tập offset Kafka còn giữ.
2. Ground truth: số lỗi theo loại/pha, lỗi kéo dài có `start` mà chưa có `end`.
3. Mỗi lỗi theo bản ghi (instant, phát ra trước `--settle-s` để Q1 kịp ghi bản tin; nhãn late/duplicate phát đúng
   lúc bản tin được gửi; `--run-id` để chỉ xét một lượt chạy của simulator) tìm bản tin của nó trong
   bronze/sensor_readings theo `message_id` (bản JSON hỏng: tìm trong payload gốc) và kiểm:
   spike có đúng giá trị đã gửi (bản vượt khoảng là invalid out_of_range); duplicate có ≥ 2 bản; late tới trễ ít nhất
   `delay_s`; malformed là invalid đúng lý do kỳ vọng.

In một JSON. Thoát 0 khi không có offset trùng, không lệch với Kafka, và mọi nhãn kiểm được đều khớp.
"""
import argparse
import json
import logging
import pathlib
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common import kafka_conf  # noqa: E402
from common.catalog import load_catalog  # noqa: E402
from streaming.bronze_stream import build_spark, config_from_env  # noqa: E402


def offsets_report(spark, cfg, path: str, compacted: set) -> dict:
    from pyspark.sql import functions as F

    df = spark.read.parquet(path).select("kafka_topic", "kafka_partition", "kafka_offset", "kafka_key", "raw_value")
    df = df.cache()
    per = {}
    for r in (df.groupBy("kafka_topic", "kafka_partition")
              .agg(F.count(F.lit(1)).alias("rows"), F.countDistinct("kafka_offset").alias("distinct"),
                   F.min("kafka_offset").alias("min"), F.max("kafka_offset").alias("max")).collect()):
        gaps = None if r["kafka_topic"] in compacted else (r["max"] - r["min"] + 1) - r["distinct"]
        per[f"{r['kafka_topic']}:{r['kafka_partition']}"] = {
            "rows": r["rows"], "min": r["min"], "max": r["max"], "duplicate_offsets": r["rows"] - r["distinct"],
            "gaps": gaps}
    topics = sorted({k.rsplit(":", 1)[0] for k in per})
    check = {"missing_in_bronze": 0, "not_in_kafka": 0, "bytes_or_key_mismatch": 0, "compared": 0}
    if topics:
        start = {t: {} for t in topics}
        end = {t: {} for t in topics}
        for key, v in per.items():
            topic, partition = key.rsplit(":", 1)
            start[topic][partition] = v["min"]
            end[topic][partition] = v["max"] + 1
        kafka = (spark.read.format("kafka").options(**kafka_conf.options(cfg.kafka_bootstrap))
                 # assign đúng các partition có trong bronze: subscribe đòi startingOffsets đủ mọi partition.
                 .option("assign", json.dumps({t: [int(p) for p in start[t]] for t in topics}))
                 .option("startingOffsets", json.dumps(start))
                 .option("endingOffsets", json.dumps(end)).option("failOnDataLoss", "false").load()
                 .select(F.col("topic").alias("kafka_topic"), F.col("partition").alias("kafka_partition"),
                         F.col("offset").alias("kafka_offset"), F.col("key").cast("string").alias("k_key"),
                         F.col("value").alias("k_value")))
        joined = kafka.join(df, ["kafka_topic", "kafka_partition", "kafka_offset"], "full_outer")
        c = joined.agg(
            F.count(F.lit(1)).alias("compared"),
            F.sum(F.when(F.col("raw_value").isNull() & F.col("k_value").isNotNull(), 1).otherwise(0)).alias("missing"),
            F.sum(F.when(F.col("k_value").isNull() & F.col("raw_value").isNotNull()
                         & ~F.col("kafka_topic").isin(*compacted), 1).otherwise(0)).alias("extra"),
            F.sum(F.when(F.col("raw_value").isNotNull() & F.col("k_value").isNotNull()
                         & ((F.col("raw_value") != F.col("k_value")) | ~F.col("kafka_key").eqNullSafe(F.col("k_key"))),
                         1).otherwise(0)).alias("mismatch")).collect()[0]
        check = {"compared": c["compared"], "missing_in_bronze": c["missing"] or 0, "not_in_kafka": c["extra"] or 0,
                 "bytes_or_key_mismatch": c["mismatch"] or 0}
    df.unpersist()
    return {"partitions": per, "kafka_check": check}


def label_check(spark, truth, sensors, settle_s: int, run_id=None) -> dict:
    """Nhãn instant ↔ bản tin cảm biến trong bronze."""
    from pyspark.sql import functions as F

    cutoff = F.lit(time.time() - settle_s).cast("timestamp")
    if run_id:
        truth = truth.filter(F.col("run_id") == run_id)
    labels = (truth.filter((F.col("quality") == "valid") & (F.col("phase") == "instant")
                           & (F.col("emitted_at") < cutoff))
              .select("fault_id", "fault", F.col("message_ids")[0].alias("message_id"), "expected", "details", "date"))
    dates = [r["date"] for r in labels.select("date").distinct().collect()]
    ids = labels.select(F.col("message_id").alias("gt_mid"))
    payload = F.get_json_object(F.col("raw_value").cast("string"), "$.payload")
    found = (sensors.filter(F.col("date").isin(dates))
             .withColumn("mid", F.coalesce(F.col("message_id"),
                                           F.nullif(F.regexp_extract(payload, '"message_id":"([^"]+)"', 1), F.lit(""))))
             .join(F.broadcast(ids), F.col("mid") == F.col("gt_mid"), "left_semi")
             .groupBy("mid")
             .agg(F.count(F.lit(1)).alias("copies"), F.first("value").alias("value"),
                  F.first("quality").alias("quality"), F.first("error_reason").alias("error_reason"),
                  F.max(F.col("ingest_time").cast("double") - F.col("event_time").cast("double")).alias("lag_s")))
    rows = labels.join(found, labels["message_id"] == found["mid"], "left").collect()
    report = {}
    mismatches = []
    for r in rows:
        stats = report.setdefault(r["fault"], {"checked": 0, "ok": 0, "missing": 0, "mismatch": 0})
        stats["checked"] += 1
        details = json.loads(r["details"] or "{}")
        if r["copies"] is None:
            stats["missing"] += 1
            mismatches.append({"fault": r["fault"], "fault_id": r["fault_id"], "problem": "không có trong bronze"})
            continue
        if r["fault"] == "spike":
            extreme = bool(details.get("extreme"))
            ok = (r["copies"] == 1 and r["value"] == details.get("sent_value")
                  and (r["quality"], r["error_reason"]) == (("invalid", "out_of_range") if extreme else ("valid", None)))
        elif r["fault"] == "duplicate":
            ok = r["copies"] >= 2
        elif r["fault"] == "late":
            ok = r["copies"] == 1 and r["lag_s"] is not None and r["lag_s"] >= float(details.get("delay_s", 0)) - 1
        else:  # malformed
            want = (r["expected"] or [""])[0].split(":", 1)[-1]
            ok = r["copies"] == 1 and r["quality"] == "invalid" and r["error_reason"] == want
        stats["ok" if ok else "mismatch"] += 1
        if not ok:
            mismatches.append({"fault": r["fault"], "fault_id": r["fault_id"], "copies": r["copies"],
                               "quality": r["quality"], "error_reason": r["error_reason"], "lag_s": r["lag_s"]})
    return {"by_fault": report, "problems": mismatches[:20]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--settle-s", type=int, default=180,
                        help="chỉ kiểm nhãn phát ra trước ngần này giây (trigger Q1 60 s, có dư)")
    parser.add_argument("--run-id", help="chỉ kiểm nhãn của một lượt chạy simulator (run_id)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    from pyspark.sql import functions as F

    cfg = config_from_env(load_catalog())
    spark = build_spark(cfg)
    truth_path = cfg.lake_path("bronze/ground_truth")
    irrigation_path = cfg.lake_path("bronze/irrigation_events")
    truth = spark.read.parquet(truth_path).cache()
    irrigation = spark.read.parquet(irrigation_path).cache()

    # (boot_id, fault_id): simulator trước ADR-0010 lặp lại cùng dãy fault_id ở mọi lượt chạy cùng seed.
    open_episodes = (truth.filter("quality = 'valid' AND phase IN ('start', 'end')").groupBy("boot_id", "fault_id")
                     .agg(F.collect_set("phase").alias("phases")).filter(~F.array_contains("phases", "end")).count())
    report = {
        "ground_truth": {
            "rows": truth.count(),
            "quality": {f"{r['quality']}/{r['error_reason'] or '-'}": r["count"]
                        for r in truth.groupBy("quality", "error_reason").count().collect()},
            "by_fault_phase": {f"{r['fault']}/{r['phase']}/{r['trigger']}": r["count"]
                               for r in truth.groupBy("fault", "phase", "trigger").count().orderBy("fault").collect()},
            "episodes_without_end": open_episodes,
            **offsets_report(spark, cfg, truth_path, set()),
            "labels_vs_sensor_bronze": label_check(spark, truth, spark.read.parquet(cfg.output_path), args.settle_s,
                                                   args.run_id),
        },
        "irrigation_events": {
            "rows": irrigation.count(),
            "by_kind_quality": {f"{r['kind']}/{r['quality']}/{r['error_reason'] or '-'}": r["count"]
                                for r in irrigation.groupBy("kind", "quality", "error_reason").count()
                                .orderBy("kind").collect()},
            **offsets_report(spark, cfg, irrigation_path, {cfg.state_topic}),
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=1, default=str))
    spark.stop()

    bad = 0
    for section in ("ground_truth", "irrigation_events"):
        part = report[section]
        bad += sum(v["duplicate_offsets"] + (v["gaps"] or 0) for v in part["partitions"].values())
        bad += sum(part["kafka_check"][k] for k in ("missing_in_bronze", "not_in_kafka", "bytes_or_key_mismatch"))
    labels = report["ground_truth"]["labels_vs_sensor_bronze"]["by_fault"]
    bad += sum(v["missing"] + v["mismatch"] for v in labels.values())
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
