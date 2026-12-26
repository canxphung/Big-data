"""B1 daily stats (ADR-0005): count/completeness/p95/tỷ lệ trong ngưỡng theo ngày địa phương, loại trùng, thiết bị im lặng.

Cần pyspark; chạy trong image Spark:
    docker run --rm -v "$PWD":/repo:ro -w /repo da_cnpm_242-spark:local \
        python3 -m unittest discover -s bigdata/tests -p 'test_spark*.py' -v
"""
import json
import pathlib
import sys
import unittest
from datetime import date, datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

try:
    from pyspark.sql import SparkSession
except ImportError:
    SparkSession = None

from batch.daily_stats import DAILY_STATS_COLUMNS, coverage, day_window, topology_keys  # noqa: E402

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
TZ = CATALOG["topology"]["timezone"]
DAY = date(2026, 12, 5)
START, END = day_window(DAY, TZ)  # 2026-12-04T17:00Z – 2026-12-05T17:00Z


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class DailyStatsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spark = (SparkSession.builder.master("local[2]").appName("test-daily-stats")
                     .config("spark.sql.session.timeZone", "UTC").config("spark.sql.shuffle.partitions", "2")
                     .getOrCreate())

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def run_stats(self, rows, computed_at):
        from batch.daily_stats import daily_stats

        readings = self.spark.createDataFrame(
            rows, "greenhouse_id string, zone_id string, sensor_type string, event_time timestamp, device_id string, "
                  "boot_id string, message_id string, value double, status string")
        keys = self.spark.createDataFrame(topology_keys(CATALOG),
                                          "greenhouse_id string, zone_id string, sensor_type string, period_s int")
        covered_s, partial = coverage(DAY, TZ, computed_at)
        df = daily_stats(readings, keys, DAY, START, END, covered_s, partial, computed_at)
        self.assertEqual(tuple(df.columns), DAILY_STATS_COLUMNS)
        return {(r["greenhouse_id"], r["zone_id"], r["sensor_type"]): r.asDict() for r in df.collect()}

    def sample_rows(self):
        rows = []
        for i in range(1, 11):  # 10 bản trong ngày, giá trị 1..10; 9 là warning, 10 là critical
            status = "normal" if i <= 8 else ("warning" if i == 9 else "critical")
            rows.append(("gh01", "z1", "temperature", START + timedelta(hours=i), f"t{i}", float(i), status))
        rows.append(("gh01", "z1", "temperature", START + timedelta(hours=3), "t3", 3.0, "normal"))  # bản trùng
        rows.append(("gh01", "z1", "temperature", START - timedelta(seconds=1), "before", 99.0, "critical"))
        rows.append(("gh01", "z1", "temperature", END, "after", 99.0, "critical"))  # 00:00 hôm sau: ngoài ngày
        rows += [("gh01", "_greenhouse", "water_level", START + timedelta(minutes=m), f"w{m}", 50.0 + m, "normal")
                 for m in range(3)]
        rows += [("gh01", "z1", "water_flow", START + timedelta(minutes=m), f"f{m}", 0.0, "unknown") for m in range(2)]
        return [(gh, z, s, t.replace(tzinfo=None), f"{gh}-{z}-{s}", "b1", m, v, st) for gh, z, s, t, m, v, st in rows]

    def test_final_day(self):
        stats = self.run_stats(self.sample_rows(), END + timedelta(hours=1))
        self.assertEqual(len(stats), 37)  # chỉ gh01 (36 luồng zone + water_level); gh02/gh03 không có dữ liệu
        self.assertEqual({k[0] for k in stats}, {"gh01"})
        t = stats[("gh01", "z1", "temperature")]
        self.assertEqual((t["count"], t["expected_count"], t["day"], t["is_partial"]), (10, 17280, DAY, False))
        self.assertAlmostEqual(t["completeness"], 10 / 17280)
        self.assertEqual((t["min_value"], t["max_value"], t["avg_value"], t["p95_value"]), (1.0, 10.0, 5.5, 10.0))
        self.assertAlmostEqual(t["pct_in_range"], 0.8)
        self.assertEqual(t["first_event"], (START + timedelta(hours=1)).replace(tzinfo=None))
        self.assertEqual(t["last_event"], (START + timedelta(hours=10)).replace(tzinfo=None))
        silent = stats[("gh01", "z2", "temperature")]
        self.assertEqual((silent["count"], silent["completeness"], silent["avg_value"], silent["pct_in_range"]),
                         (0, 0.0, None, None))
        tank = stats[("gh01", "_greenhouse", "water_level")]
        self.assertEqual((tank["count"], tank["expected_count"]), (3, 8640))
        flow = stats[("gh01", "z1", "water_flow")]
        self.assertEqual((flow["count"], flow["expected_count"]), (2, 43200))
        self.assertIsNone(flow["pct_in_range"])  # water_flow không có luật tĩnh

    def test_partial_day_caps_completeness(self):
        computed_at = START + timedelta(seconds=40)  # 40 s đầu ngày: kỳ vọng 8 bản temperature
        rows = [("gh01", "z1", "temperature", (START + timedelta(seconds=s)).replace(tzinfo=None),
                 "gh01-z1-temperature", "b1", f"m{s}", 20.0, "normal")
                for s in range(0, 40, 4)]  # 10 bản > 8 kỳ vọng
        stats = self.run_stats(rows, computed_at)
        t = stats[("gh01", "z1", "temperature")]
        self.assertEqual((t["count"], t["expected_count"], t["completeness"], t["is_partial"]), (10, 8, 1.0, True))
        self.assertEqual(stats[("gh01", "z1", "soil_ph")]["expected_count"], 0)
        self.assertIsNone(stats[("gh01", "z1", "soil_ph")]["completeness"])  # chưa tới chu kỳ đầu tiên


if __name__ == "__main__":
    unittest.main()
