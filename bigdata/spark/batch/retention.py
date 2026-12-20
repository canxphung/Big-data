"""Xóa partition `date=` (ngày UTC) của bronze/sensor_readings và silver quá tuổi; không chạm checkpoint, backfill, gold.

Bronze là output của file sink Q1: xóa thư mục không sửa `_spark_metadata`, nên mọi chỗ đọc bronze phải dùng
`common.transforms.bronze_schema` và lọc theo `date` (B0 và verify_q1 đã làm vậy). Ngưỡng tối thiểu `MIN_DAYS` giữ đủ
ngày cho B0 (xét lại vài ngày gần nhất), B2 (7 ngày silver) và B3 (14 ngày silver).
"""
import argparse
import json
import logging
import os
import pathlib
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common import lake  # noqa: E402

log = logging.getLogger("lake_retention")
DATE_PREFIX = "date="
MIN_DAYS = 30


def check_days(name: str, days: int) -> int:
    """0 = tắt; còn lại phải ≥ `MIN_DAYS`."""
    if days < 0 or 0 < days < MIN_DAYS:
        raise ValueError(f"{name} phải là 0 (giữ) hoặc ≥ {MIN_DAYS} ngày, nhận {days}")
    return days


def expired_dates(names: Iterable[str], cutoff: date) -> list[str]:
    expired = []
    for name in names:
        if not name.startswith(DATE_PREFIX):
            continue
        try:
            value = date.fromisoformat(name[len(DATE_PREFIX):])
        except ValueError:
            continue
        if value < cutoff:
            expired.append(value.isoformat())
    return sorted(set(expired))


def partition_dates(spark, root: str) -> list[str]:
    path, fs = lake._fs(spark, root)
    if not fs.exists(path):
        return []
    return [status.getPath().getName() for status in fs.listStatus(path) if status.isDirectory()]


def clean_dataset(spark, root: str, retention_days: int, today: date, dry_run: bool = False) -> dict:
    if retention_days <= 0:
        return {"root": root, "enabled": False, "deleted": [], "would_delete": []}
    cutoff = today - timedelta(days=retention_days)
    expired = expired_dates(partition_dates(spark, root), cutoff)
    deleted, would_delete = [], []
    for day in expired:
        target = f"{root.rstrip('/')}/{DATE_PREFIX}{day}"
        if dry_run:
            would_delete.append(target)
        elif lake.delete(spark, target, recursive=True):
            deleted.append(target)
        else:
            raise IOError(f"Không xóa được partition {target}")
    log.info("Retention %s: cutoff %s, %s %d ngày", root, cutoff,
             "sẽ xóa" if dry_run else "đã xóa", len(expired))
    return {"root": root, "enabled": True, "cutoff": cutoff.isoformat(),
            "deleted": deleted, "would_delete": would_delete}


def build_spark():
    from pyspark.sql import SparkSession

    return lake.configure(SparkSession.builder.appName("greenhouse-lake-retention")).getOrCreate()


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bronze-days", type=int, default=int(os.getenv("BRONZE_RETENTION_DAYS", "365")))
    parser.add_argument("--silver-days", type=int, default=int(os.getenv("SILVER_RETENTION_DAYS", "0")),
                        help="0 = giữ vĩnh viễn theo contract")
    parser.add_argument("--today", default=datetime.now(timezone.utc).date().isoformat())
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--result-file")
    args = parser.parse_args(list(argv) if argv is not None else None)
    today = date.fromisoformat(args.today)
    check_days("BRONZE_RETENTION_DAYS", args.bronze_days)
    check_days("SILVER_RETENTION_DAYS", args.silver_days)
    spark = build_spark()
    try:
        uri = lake.lake_uri()
        result = {"today": today.isoformat(), "dry_run": args.dry_run,
                  "datasets": [clean_dataset(spark, lake.bronze_path(uri), args.bronze_days, today, args.dry_run),
                               clean_dataset(spark, lake.silver_path(uri), args.silver_days, today, args.dry_run)]}
        if args.silver_days > 0:
            for item in result["datasets"][1]["deleted"] + result["datasets"][1]["would_delete"]:
                day = item.rsplit("date=", 1)[1]
                manifest = lake.silver_manifest_path(uri, day)
                if args.dry_run or lake.delete(spark, manifest):
                    log.info("%s manifest %s", "Sẽ xóa" if args.dry_run else "Đã xóa", manifest)
        if args.result_file:
            pathlib.Path(args.result_file).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.exit(main())
