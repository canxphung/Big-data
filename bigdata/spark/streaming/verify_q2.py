"""Đối chiếu Q2: mọi bản tin valid trong Kafka có đúng một dòng trong Cassandra `iot.sensor_readings`.

    docker compose --profile pipeline run --rm --no-deps spark_streaming \\
        /opt/spark/bin/spark-submit --master 'local[2]' /opt/app/streaming/verify_q2.py --window-min 20

Đọc Kafka `iot.sensor.raw` (batch) cho các record có `ingest_time` trong [bây giờ − window, bây giờ − settle],
áp dụng cùng transform với Q2, rồi so với các dòng Cassandra của những ngày liên quan theo khóa logic
(greenhouse, zone, sensor, day, device_id, boot_id, message_id):

- thiếu: bản valid có trong Kafka mà không có dòng nào trong Cassandra;
- trùng: một bản tin (device_id, boot_id, message_id) có hơn một dòng (khác `event_time`) trong Cassandra.

`settle` chừa thời gian cho batch đang chạy ghi xong. Thoát 0 khi thiếu = 0 và trùng = 0.
"""
import argparse
import logging
import pathlib
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common import kafka_conf  # noqa: E402
from common.catalog import load_catalog  # noqa: E402
from common.transforms import EVENT_IDENTITY, cassandra_rows, catalog_frame, parse_readings  # noqa: E402
from streaming.stream_processor import build_spark, config_from_env  # noqa: E402

LOGICAL_KEY = ["greenhouse_id", "zone_id", "sensor_type", "day", *EVENT_IDENTITY]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--window-min", type=float, default=20.0, help="độ dài cửa sổ kiểm tra (phút)")
    parser.add_argument("--settle-s", type=float, default=60.0, help="bỏ qua record mới hơn ngần này giây")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    from pyspark.sql import functions as F

    catalog_doc = load_catalog()
    cfg = config_from_env(catalog_doc)
    spark = build_spark(cfg)
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - int(args.window_min * 60_000)
    end_ms = now_ms - int(args.settle_s * 1000)

    raw = (spark.read.format("kafka")
           .options(**kafka_conf.options(cfg.kafka_bootstrap))
           .option("subscribe", cfg.kafka_topic)
           .option("startingTimestamp", str(start_ms))
           .option("endingOffsets", "latest")
           .load()
           .select("value"))
    readings = parse_readings(raw, catalog_frame(spark, catalog_doc), cfg.greenhouse_tz, cfg.max_future_s)
    in_window = F.to_timestamp("ingest_time").between(F.lit(start_ms / 1000).cast("timestamp"),
                                                      F.lit(end_ms / 1000).cast("timestamp"))
    readings = readings.filter(in_window).cache()
    total = readings.count()
    invalid = readings.filter("quality = 'invalid'").count()
    expected = cassandra_rows(readings, cfg.greenhouse_scope_key).select(*LOGICAL_KEY).distinct().cache()
    expected_count = expected.count()
    days = [r["day"] for r in expected.select("day").distinct().collect()]

    stored = (spark.read.format("org.apache.spark.sql.cassandra")
              .options(keyspace=cfg.cassandra_keyspace, table=cfg.cassandra_table).load()
              .filter(F.col("day").isin(days))
              .select(*LOGICAL_KEY, "event_time"))
    missing = expected.join(stored.select(*LOGICAL_KEY).distinct(), LOGICAL_KEY, "left_anti")
    missing_count = missing.count()
    duplicates = stored.groupBy(*LOGICAL_KEY).count().filter("count > 1").count()

    print(f"Cửa sổ ingest_time: {args.window_min:g} phút, bỏ {args.settle_s:g} s cuối; ngày: {sorted(str(d) for d in days)}")
    print(f"Kafka: {total} record, {invalid} invalid, {expected_count} bản valid khác nhau (theo device_id, boot_id, message_id)")
    print(f"Cassandra: thiếu {missing_count}, bản tin có nhiều dòng {duplicates}")
    if missing_count:
        missing.show(10, truncate=False)
    ok = expected_count > 0 and missing_count == 0 and duplicates == 0
    print("OK" if ok else "CÓ LỖI" if expected_count else "Không có dữ liệu trong cửa sổ")
    spark.stop()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
