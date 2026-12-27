"""B1 — thống kê theo ngày (A06-03, ADR-0005, ADR-0007): silver → `iot.sensor_daily_stats`.

    spark-submit --master 'local[2]' batch/daily_stats.py [--date YYYY-MM-DD|today|yesterday ...] [--source silver|cassandra]

Không có `--date`: hôm nay. `day` là ngày theo giờ địa phương `topology.timezone` của catalog. Với mỗi ngày:

1. Đọc các ngày UTC phủ ngày địa phương (2 ngày với UTC+7), lọc event_time trong [00:00, 24:00) giờ địa phương.
   Nguồn mặc định là silver (B0, `date`/`greenhouse_id` là partition nên chỉ đọc đúng thư mục, giữ vĩnh viễn).
   `--source cassandra` đọc `iot.sensor_readings` (TTL 30 ngày; bộ lọc IN đủ partition key được đẩy xuống Cassandra),
   dùng để đối chiếu hai nguồn.
2. Mỗi bản tin (device_id, boot_id, message_id) đếm một lần (silver đã loại trùng; lọc thêm để completeness không tăng vì bản trùng).
3. Mỗi (nhà kính, zone, cảm biến) của topology: count, avg/min/max/stddev, p95 (`percentile_approx`), tỷ lệ status
   normal trên số bản có status đánh giá được, completeness = min(count / expected_count, 1) với
   expected_count = floor(số giây đã tính / period_s của catalog). Ngày đang chạy: số giây tính tới lúc chạy
   (`is_partial = true`). Nhà kính không có bản nào trong ngày thì không ghi dòng nào (chưa triển khai hoặc pipeline
   dừng cả ngày); trong nhà kính có dữ liệu, thiết bị im lặng cả ngày có dòng count = 0.
4. Upsert theo khóa `((greenhouse_id, sensor_type), day, zone_id)`: chạy lại cùng ngày cho cùng kết quả nếu raw không
   đổi, không cộng dồn.

Dataset "live". B1 chỉ đọc silver đã có; scheduler chạy B0 trước B1 (`batch/scheduler.py`).
"""
import argparse
import logging
import pathlib
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

if __package__ in (None, ""):  # chạy bằng spark-submit đường dẫn file
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

log = logging.getLogger("daily_stats")

STATS_TABLE = "sensor_daily_stats"
READINGS_TABLE = "sensor_readings"
RATED_STATUSES = ("normal", "warning", "critical")
# Cột của iot.sensor_daily_stats, đúng thứ tự trong packages/contracts/cql/schema.cql.
DAILY_STATS_COLUMNS = ("greenhouse_id", "sensor_type", "day", "zone_id", "avg_value", "min_value", "max_value",
                       "p95_value", "stddev_value", "count", "expected_count", "pct_in_range", "completeness",
                       "first_event", "last_event", "is_partial", "computed_at")


# --- Phần thuần Python (test không cần Spark) ------------------------------------------------------

def day_window(day: date, tz: str) -> Tuple[datetime, datetime]:
    """[00:00, 00:00 hôm sau) giờ địa phương, đổi ra UTC."""
    zone = ZoneInfo(tz)
    start = datetime.combine(day, datetime.min.time(), tzinfo=zone)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=zone)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def utc_days(start: datetime, end: datetime) -> List[date]:
    """Các ngày UTC (bucket `day` của sensor_readings) giao với [start, end)."""
    days, current = [], start.date()
    last = (end - timedelta(microseconds=1)).date()
    while current <= last:
        days.append(current)
        current += timedelta(days=1)
    return days


def coverage(day: date, tz: str, computed_at: datetime) -> Tuple[int, bool]:
    """(số giây của ngày đã trôi qua lúc tính, ngày còn dang dở?). Ngày tương lai là lỗi."""
    start, end = day_window(day, tz)
    if computed_at <= start:
        raise ValueError(f"{day} chưa bắt đầu theo giờ {tz}")
    if computed_at >= end:
        return int((end - start).total_seconds()), False
    return int((computed_at - start).total_seconds()), True


def topology_keys(catalog: dict) -> List[Tuple[str, str, str, int]]:
    """(greenhouse_id, zone_id lưu trữ, sensor_type, period_s) của mọi luồng trong topology.

    ID theo quy ước của simulator: gh01..ghNN, z1..zN; cảm biến scope greenhouse dùng greenhouse_scope_key.
    """
    topology = catalog["topology"]
    zones = [f"z{z}" for z in range(1, int(topology["zones_per_greenhouse"]) + 1)]
    keys = []
    for g in range(1, int(topology["greenhouses"]) + 1):
        gh = f"gh{g:02d}"
        for sensor in catalog["sensors"]:
            for zone in ([topology["greenhouse_scope_key"]] if sensor["scope"] == "greenhouse" else zones):
                keys.append((gh, zone, sensor["sensor_type"], int(sensor["period_s"])))
    return keys


def parse_day(value: str, today: date) -> date:
    if value == "today":
        return today
    if value == "yesterday":
        return today - timedelta(days=1)
    return date.fromisoformat(value)


# --- Spark -------------------------------------------------------------------------------------------

def read_readings(spark, keyspace: str, keys: Sequence[Tuple[str, str, str, int]], start: datetime, end: datetime):
    from pyspark.sql import functions as F

    ghs = sorted({k[0] for k in keys})
    zones = sorted({k[1] for k in keys})
    sensors = sorted({k[2] for k in keys})
    return (spark.read.format("org.apache.spark.sql.cassandra")
            .options(keyspace=keyspace, table=READINGS_TABLE).load()
            .filter(F.col("greenhouse_id").isin(ghs) & F.col("zone_id").isin(zones)
                    & F.col("sensor_type").isin(sensors) & F.col("day").isin(utc_days(start, end))
                    & (F.col("event_time") >= F.lit(start)) & (F.col("event_time") < F.lit(end)))
            .select("greenhouse_id", "zone_id", "sensor_type", "event_time", "device_id", "boot_id", "message_id",
                    "value", "status"))


def read_silver(spark, path: str, keys: Sequence[Tuple[str, str, str, int]], start: datetime, end: datetime):
    from pyspark.sql import functions as F

    ghs = sorted({k[0] for k in keys})
    return (spark.read.parquet(path)
            .filter(F.col("date").isin(utc_days(start, end)) & F.col("greenhouse_id").isin(ghs)
                    & (F.col("event_time") >= F.lit(start)) & (F.col("event_time") < F.lit(end)))
            .select("greenhouse_id", "zone_id", "sensor_type", "event_time", "device_id", "boot_id", "message_id",
                    "value", "status"))


def daily_stats(readings, keys_df, day: date, start: datetime, end: datetime, covered_s: int, is_partial: bool,
                computed_at: datetime):
    """`readings`: greenhouse_id, zone_id, sensor_type, event_time (timestamp), device_id, boot_id,
    message_id, value, status.
    `keys_df`: greenhouse_id, zone_id, sensor_type, period_s của topology. Trả DataFrame theo DAILY_STATS_COLUMNS."""
    from pyspark.sql import functions as F

    from common.transforms import EVENT_IDENTITY

    key = ["greenhouse_id", "zone_id", "sensor_type"]
    rows = (readings.filter((F.col("event_time") >= F.lit(start)) & (F.col("event_time") < F.lit(end)))
            .dropDuplicates([*key, *EVENT_IDENTITY]))
    rated = F.col("status").isin(*RATED_STATUSES)
    agg = rows.groupBy(*key).agg(
        F.count(F.lit(1)).alias("n"),
        F.avg("value").alias("avg_value"), F.min("value").alias("min_value"), F.max("value").alias("max_value"),
        F.expr("percentile_approx(value, 0.95, 10000)").alias("p95_value"),
        F.stddev_samp("value").alias("stddev_value"),
        F.sum(F.when(F.col("status") == "normal", 1).otherwise(0)).alias("n_normal"),
        F.sum(F.when(rated, 1).otherwise(0)).alias("n_rated"),
        F.min("event_time").alias("first_event"), F.max("event_time").alias("last_event"))
    active = agg.select("greenhouse_id").distinct()
    full = keys_df.join(active, "greenhouse_id").join(agg, key, "left")
    count = F.coalesce(F.col("n"), F.lit(0)).cast("long")
    expected = F.floor(F.lit(covered_s) / F.col("period_s")).cast("long")
    return full.select(
        "greenhouse_id", "sensor_type", F.lit(day).cast("date").alias("day"), "zone_id",
        "avg_value", "min_value", "max_value", "p95_value", "stddev_value",
        count.alias("count"), expected.alias("expected_count"),
        F.when(F.col("n_rated") > 0, F.col("n_normal") / F.col("n_rated")).alias("pct_in_range"),
        F.when(expected > 0, F.least(count / expected, F.lit(1.0))).alias("completeness"),
        "first_event", "last_event",
        F.lit(is_partial).alias("is_partial"), F.lit(computed_at).cast("timestamp").alias("computed_at"))


def run_day(spark, catalog: dict, day: date, keyspace: str, computed_at: Optional[datetime] = None,
            source: str = "silver", silver: Optional[str] = None) -> Dict[str, object]:
    from pyspark.sql import functions as F

    tz = catalog["topology"]["timezone"]
    computed_at = computed_at or datetime.now(timezone.utc)
    covered_s, is_partial = coverage(day, tz, computed_at)
    start, end = day_window(day, tz)
    keys = topology_keys(catalog)
    keys_df = spark.createDataFrame(keys, "greenhouse_id string, zone_id string, sensor_type string, period_s int")
    readings = (read_silver(spark, silver, keys, start, end) if source == "silver"
                else read_readings(spark, keyspace, keys, start, end))
    stats = daily_stats(readings, keys_df, day, start, end, covered_s, is_partial, computed_at).persist()
    try:
        summary = stats.agg(F.count(F.lit(1)).alias("rows"), F.sum("count").alias("readings"),
                            F.sum("expected_count").alias("expected"),
                            F.countDistinct("greenhouse_id").alias("greenhouses")).first().asDict()
        if summary["rows"]:
            (stats.write.format("org.apache.spark.sql.cassandra")
             .options(keyspace=keyspace, table=STATS_TABLE).mode("append").save())
    finally:
        stats.unpersist()
    summary.update(day=day.isoformat(), is_partial=is_partial, covered_s=covered_s, source=source)
    return summary


def main(argv: Optional[Iterable[str]] = None) -> int:
    import os

    from pyspark.sql import SparkSession

    from common import cassandra_conf, lake
    from common.catalog import load_catalog

    parser = argparse.ArgumentParser(description="B1 daily stats → iot.sensor_daily_stats")
    parser.add_argument("--date", action="append", default=[],
                        help="YYYY-MM-DD, today hoặc yesterday (giờ địa phương); lặp lại được. Mặc định: today")
    parser.add_argument("--source", choices=("silver", "cassandra"), default=os.environ.get("DAILY_STATS_SOURCE", "silver"),
                        help="silver (mặc định, B0) hoặc cassandra (iot.sensor_readings, để đối chiếu)")
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    catalog = load_catalog()
    tz = catalog["topology"]["timezone"]
    today = datetime.now(ZoneInfo(tz)).date()
    days = sorted({parse_day(value, today) for value in args.date or ["today"]})
    keyspace = os.environ.get("CASSANDRA_KEYSPACE", "iot")
    builder = (SparkSession.builder.appName("greenhouse-daily-stats")
               .config("spark.sql.session.timeZone", "UTC")
               .config("spark.sql.shuffle.partitions", os.environ.get("SPARK_SHUFFLE_PARTITIONS", "4")))
    spark = cassandra_conf.configure(lake.configure(builder)).getOrCreate()
    spark.sparkContext.setLogLevel("WARN")
    try:
        for day in days:
            started = time.monotonic()
            s = run_day(spark, catalog, day, keyspace, source=args.source, silver=lake.silver_path(lake.lake_uri()))
            completeness = (s["readings"] or 0) / s["expected"] if s["expected"] else 0
            log.info("B1 %s (%s, %d s đã tính, nguồn %s): %d dòng → %s.%s, %d nhà kính, %s bản / %s kỳ vọng (%.1f%%), "
                     "%.1f s", s["day"], "tạm" if s["is_partial"] else "chốt", s["covered_s"], s["source"], s["rows"],
                     keyspace, STATS_TABLE,
                     s["greenhouses"], s["readings"] or 0, s["expected"] or 0, 100 * completeness,
                     time.monotonic() - started)
    finally:
        spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
