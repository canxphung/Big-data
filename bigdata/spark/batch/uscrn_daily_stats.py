"""Tính lại thống kê ngày (B1) cho toàn bộ một lượt `uscrn_load.py`, để đo B1 theo lượng lịch sử (E8).

    spark-submit --master 'local[2]' batch/uscrn_daily_stats.py --run-id uscrn-2024

Dùng `read_silver` và `daily_stats` của B1 (`daily_stats.py`), mỗi ngày địa phương một lần như lịch chạy thật. Khác B1
thật ở ba chỗ: danh sách zone lấy từ manifest của lượt (không phải topology của catalog), chu kỳ 300 s, và kết quả ghi
Parquet vào `{root}/gold/sensor_daily_stats` thay vì bảng phục vụ `iot.sensor_daily_stats` (bảng đó là của live). Vì thế
thời gian đo ở đây KHÔNG gồm ghi Cassandra. Mỗi ngày kiểm: tổng `count` = số dòng silver trong ngày địa phương đó.

Kết quả và thời gian từng ngày ghi vào `{root}/gold/_reports/uscrn_daily_stats.json`.
"""
import argparse
import json
import logging
import pathlib
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import List

if __package__ in (None, ""):  # chạy bằng spark-submit đường dẫn file
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from batch.daily_stats import daily_stats, day_window, read_silver
from batch.uscrn_load import SENSORS, STEP_S

log = logging.getLogger("uscrn_daily_stats")


def full_local_days(start_iso: str, end_iso: str, tz: str) -> List[date]:
    """Các ngày địa phương nằm trọn trong [start, end)."""
    start, end = (datetime.fromisoformat(v.replace("Z", "+00:00")) for v in (start_iso, end_iso))
    day, days = start.date(), []
    while day <= end.date():
        first, last = day_window(day, tz)
        if first >= start and last <= end:
            days.append(day)
        day += timedelta(days=1)
    return days


def topology_keys(manifest: dict) -> list:
    return [(z["greenhouse_id"], z["zone_id"], s, STEP_S)
            for z in manifest["source"]["zones"].values() for s in SENSORS]


def rebuild(spark, root: str, manifest: dict, tz: str, computed_at: datetime) -> dict:
    from pyspark.sql import functions as F

    from common import lake

    keys = topology_keys(manifest)
    keys_df = spark.createDataFrame(keys, "greenhouse_id string, zone_id string, sensor_type string, period_s int")
    silver, target = lake.silver_path(root), lake.gold_path(root, "sensor_daily_stats")
    days, started = [], time.monotonic()
    for day in full_local_days(manifest["start"], manifest["end"], tz):
        t = time.monotonic()
        start, end = day_window(day, tz)
        stats = daily_stats(read_silver(spark, silver, keys, start, end), keys_df, day, start, end,
                            int((end - start).total_seconds()), False, computed_at).persist()
        try:
            s = stats.agg(F.count(F.lit(1)).alias("rows"), F.sum("count").alias("readings"),
                          F.sum("expected_count").alias("expected")).first().asDict()
            (stats.write.mode("overwrite").option("partitionOverwriteMode", "dynamic").partitionBy("day")
             .parquet(target))
        finally:
            stats.unpersist()
        days.append({"day": day.isoformat(), **s, "duration_s": round(time.monotonic() - t, 2)})
    duration = round(time.monotonic() - started, 1)
    # Đối chiếu bằng một lượt quét riêng trên silver, không qua daily_stats.
    local_day = F.to_date(F.from_utc_timestamp("event_time", tz))
    counted = {r["d"].isoformat(): r["n"] for r in spark.read.parquet(silver).groupBy(local_day.alias("d"))
               .agg(F.count(F.lit(1)).alias("n")).collect()}
    wrong = [d["day"] for d in days if (d["readings"] or 0) != counted.get(d["day"], 0)]
    return {"days": days, "duration_s": duration, "mismatched_days": wrong, "ok": bool(days) and not wrong}


def main(argv=None) -> int:
    from batch.backfill_ingest import build_spark
    from common import lake
    from common.catalog import load_catalog

    parser = argparse.ArgumentParser(description="B1 cho toàn bộ một lượt USCRN")
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = lake.backfill_root(lake.lake_uri(), args.run_id)
    spark = build_spark("greenhouse-uscrn-daily-stats")
    try:
        manifest = json.loads(lake.read_text(spark, f"{root}/_manifest.json") or "null")
        if not manifest or not manifest.get("ok") or "zones" not in manifest.get("source", {}):
            log.error("Lượt %s chưa nạp bằng uscrn_load.py, hoặc nạp không đạt kiểm tra", args.run_id)
            return 2
        now = datetime.now(timezone.utc)
        result = rebuild(spark, root, manifest, load_catalog()["topology"]["timezone"], now)
        lake.write_text(spark, f"{root}/gold/_reports/uscrn_daily_stats.json",
                        json.dumps({"run_id": args.run_id, "computed_at": now.isoformat(timespec="seconds"), **result},
                                   ensure_ascii=False, indent=1))
    finally:
        spark.stop()
    log.info("%s: B1 %d ngày trong %.1f s, %d bản; ngày lệch với silver: %s", args.run_id, len(result["days"]),
             result["duration_s"], sum(d["readings"] or 0 for d in result["days"]), result["mismatched_days"] or "không")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
