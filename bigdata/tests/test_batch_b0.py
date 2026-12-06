"""B0 và scheduler B0 → B1 (ADR-0007), phần không cần Spark: ngày cần xét, chữ ký bronze, file mồ côi, hàng chờ B1."""
import pathlib
import sys
import unittest
from datetime import date, datetime
from datetime import time as dtime
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

from batch.compact_and_clean import (bronze_signature, default_dates, orphans, parse_date,  # noqa: E402
                                     partition_of)
from batch.scheduler import Plan, b1_command, local_days_touching, submit_command  # noqa: E402
from common import lake  # noqa: E402

TZ = ZoneInfo("Asia/Ho_Chi_Minh")


class CompactPlanTest(unittest.TestCase):
    def test_default_dates_and_parse(self):
        today = date(2026, 12, 6)
        self.assertEqual(default_dates(today, 2), [date(2026, 12, 4), date(2026, 12, 5), today])
        self.assertEqual(default_dates(today, 0), [today])
        with self.assertRaises(ValueError):
            default_dates(today, -1)
        self.assertEqual(parse_date("yesterday", today), date(2026, 12, 5))
        self.assertEqual(parse_date("2026-12-01", today), date(2026, 12, 1))

    def test_signature_depends_only_on_file_names(self):
        a = ["hdfs://nn/iot/bronze/sensor_readings/date=2026-12-05/sensor_type=co2/part-1-x.parquet",
             "hdfs://nn/iot/bronze/sensor_readings/date=2026-12-05/sensor_type=light/part-0-y.parquet"]
        self.assertEqual(bronze_signature(a), bronze_signature(reversed(a)))
        self.assertEqual(bronze_signature(a)["files"], 2)
        self.assertNotEqual(bronze_signature(a), bronze_signature(a + [a[0].replace("x.parquet", "z.parquet")]))
        self.assertTrue(partition_of(a[0], date(2026, 12, 5)))
        self.assertFalse(partition_of(a[0], date(2026, 12, 15)))

    def test_orphans_skip_committed_and_recent_files(self):
        now = 10_000_000
        listed = {"old-orphan": now - 7200_000, "new-orphan": now - 60_000, "committed": now - 7200_000}
        self.assertEqual(orphans(listed, {"committed"}, now, 3600), ["old-orphan"])
        self.assertEqual(orphans(listed, {"committed"}, now, 30), ["new-orphan", "old-orphan"])

    def test_lake_paths(self):
        uri = lake.lake_uri({"LAKE_URI": "hdfs://namenode:8020/iot/"})
        self.assertEqual(lake.silver_path(uri), "hdfs://namenode:8020/iot/silver/sensor_readings")
        self.assertEqual(lake.silver_manifest_path(uri, "2026-12-05"),
                         "hdfs://namenode:8020/iot/silver/_manifests/sensor_readings/date=2026-12-05.json")
        contract = lake.load_contract({})
        silver = contract["datasets"]["silver/sensor_readings"]
        self.assertEqual(silver["path"].format(lake_uri=uri), lake.silver_path(uri))
        self.assertEqual(silver["manifest"].format(lake_uri=uri, date="2026-12-05"),
                         lake.silver_manifest_path(uri, "2026-12-05"))


class SchedulerB0Test(unittest.TestCase):
    def test_late_data_reopens_local_days_that_touch_changed_utc_dates(self):
        today = date(2026, 12, 6)
        # Ngày địa phương L = [L-1 17:00Z, L 17:00Z): UTC 05/12 chạm ngày 05/12 và 06/12 (hôm nay, đã đến hạn sẵn).
        self.assertEqual(local_days_touching(["2026-12-05"], TZ, today, 2), {date(2026, 12, 5)})
        self.assertEqual(local_days_touching(["2026-12-04"], TZ, today, 2), {date(2026, 12, 4), date(2026, 12, 5)})
        self.assertEqual(local_days_touching(["2026-12-06"], TZ, today, 2), set())  # chỉ chạm hôm nay
        self.assertEqual(local_days_touching([], TZ, today, 2), set())

    def test_pending_days_survive_a_failed_b1(self):
        plan = Plan(900, dtime(0, 10))
        now = datetime(2026, 12, 6, 9, 0, tzinfo=TZ)
        due = plan.due(now)  # hôm qua (chốt) và hôm nay
        self.assertEqual(plan.b1_days(due, {date(2026, 12, 4)}),
                         [date(2026, 12, 4), date(2026, 12, 5), date(2026, 12, 6)])
        plan.b1_done(False)
        self.assertEqual(plan.b1_days([date(2026, 12, 6)], set()), [date(2026, 12, 4), date(2026, 12, 6)])
        plan.b1_done(True)
        self.assertEqual(plan.b1_days([date(2026, 12, 6)], set()), [date(2026, 12, 6)])

    def test_commands(self):
        env = {"SPARK_SUBMIT": "spark-submit"}
        self.assertEqual(b1_command([date(2026, 12, 5), date(2026, 12, 6)], env)[-4:],
                         ["--date", "2026-12-05", "--date", "2026-12-06"])
        cmd = submit_command("compact_and_clean.py", ["--result-file", "/tmp/r.json"], env)
        self.assertEqual(cmd[0], "spark-submit")
        self.assertEqual(cmd[-3:], ["/opt/app/batch/compact_and_clean.py", "--result-file", "/tmp/r.json"])


if __name__ == "__main__":
    unittest.main()
