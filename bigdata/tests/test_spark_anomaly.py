"""B2 (ADR-0010) trên Spark: feature theo giờ (lưới zone, mực nước join theo nhà kính, cảm biến thiếu), z-score hai
cách, KMeans, tương quan, và một lần chạy run_day trên lake tạm (ghi gold, báo cáo, chạy lại cho cùng kết quả).

Cần pyspark; chạy trong image Spark:
    docker run --rm -v "$PWD":/repo:ro -w /repo da_cnpm_242-spark:local \\
        python3 -m unittest discover -s bigdata/tests -p 'test_spark*.py' -v
"""
import json
import pathlib
import random
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

try:
    from pyspark.sql import SparkSession
except ImportError:
    SparkSession = None

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
H = datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)   # 15:00 giờ VN, ngày địa phương 2026-12-06
DAY = date(2026, 12, 6)
SILVER_SCHEMA = ("greenhouse_id string, zone_id string, sensor_type string, device_id string, message_id string, "
                 "boot_id string, event_time timestamp, value double")


def reading(device, t, value, boot="boot-a"):
    parts = device.split("-")
    zone, sensor = (parts[1], parts[2]) if len(parts) == 3 else ("_greenhouse", parts[1])
    return (parts[0], zone, sensor, device, f"{device}@{t.timestamp():.3f}", boot, t, float(value))


def series(device, start, seconds, period, value_at, boot="boot-a"):
    return [reading(device, start + timedelta(seconds=i * period), value_at(i), boot)
            for i in range(int(seconds // period))]


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class AnomalySparkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spark = (SparkSession.builder.master("local[2]").appName("b2-test")
                     .config("spark.sql.session.timeZone", "UTC")
                     .config("spark.sql.shuffle.partitions", "2")
                     .config("spark.ui.enabled", "false")
                     .getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def frame(self, rows):
        return self.spark.createDataFrame(rows, SILVER_SCHEMA)

    def test_hourly_features_grid_join_and_missing(self):
        from batch.correlation_anomaly import hourly_columns, hourly_features

        rows = (series("gh01-z1-temperature", H, 5400, 5, lambda i: 20 + (i % 2))   # giờ 1 đủ, giờ 2 nửa đầu
                + series("gh01-water_level", H, 3600, 10, lambda i: 80.0)
                + series("gh01-z2-humidity", H, 100, 10, lambda i: 60.0))
        cutoff = (H + timedelta(seconds=5400)).timestamp()
        out = hourly_features(self.frame(rows), CATALOG, cutoff, H + timedelta(hours=3))
        self.assertEqual(out.columns, hourly_columns(CATALOG))
        got = {(r["zone_id"], r["hour_start"].replace(tzinfo=timezone.utc)): r for r in out.collect()}
        # Lưới: mọi zone của topology trong giờ nhà kính có dữ liệu; gh02/gh03 không có dữ liệu thì không có dòng.
        self.assertEqual(sorted(z for z, h in got if h == H), ["z1", "z2", "z3", "z4"])
        z1 = got[("z1", H)]
        self.assertEqual((z1["temperature_n"], z1["temperature_coverage"], z1["temperature_mean"]), (720, 1.0, 20.5))
        self.assertEqual((z1["water_level_n"], z1["water_level_mean"]), (360, 80.0))   # join theo nhà kính
        self.assertEqual((z1["covered_s"], z1["complete"], z1["hour_local"], z1["day"]), (3600, True, 15, DAY))
        self.assertEqual(z1["sensors_present"], 2)
        z3 = got[("z3", H)]
        self.assertEqual((z3["temperature_n"], z3["temperature_coverage"]), (0, 0.0))
        self.assertIsNone(z3["temperature_mean"])                                    # thiếu: null, không phải 0
        self.assertEqual((z3["water_level_n"], z3["sensors_present"]), (360, 1))
        self.assertEqual(got[("z2", H)]["humidity_n"], 10)
        partial = got[("z1", H + timedelta(hours=1))]
        self.assertEqual((partial["covered_s"], partial["complete"], partial["temperature_n"]), (1800, False, 360))
        self.assertEqual(partial["temperature_coverage"], 1.0)

    def test_point_scores_local_vs_level(self):
        from batch.correlation_anomaly import B2Config, point_flags, point_scores, sensor_params

        rng = random.Random(1)
        noise = [rng.gauss(0, 0.1) for _ in range(2000)]
        start = H + timedelta(hours=1)
        spike_i, step_i, gap_i = 100, 300, 500

        def value(i):
            v = 25 + noise[i] + (3.0 if i >= 720 + step_i else 0.0)
            return v + (5.0 if i == 720 + spike_i else 0.0)

        rows = [r for r in series("gh01-z1-temperature", H, 7200, 5, value)
                # Lỗ 10 phút: bản đầu tiên sau lỗ không có bản kề trước.
                if not (720 + gap_i - 120 <= (r[6] - H).total_seconds() / 5 < 720 + gap_i)]
        params = self.spark.createDataFrame(sensor_params(CATALOG, 0.001),
                                            "sensor_type string, period_s int, max_gap_ms long, floor double")
        cfg = B2Config()
        spike_id = f"gh01-z1-temperature@{(H + timedelta(seconds=5 * (720 + spike_i))).timestamp():.3f}"
        scored = point_scores(self.frame(rows), params, start, start + timedelta(hours=1), cfg)
        counts, flags = point_flags(scored, [spike_id], cfg)
        local = [f for f in flags if f["method"] == "zscore_local"]
        level = [f for f in flags if f["method"] == "zscore_level"]
        self.assertEqual([f["message_id"] for f in local], [spike_id])
        self.assertGreater(local[0]["score"], 20)
        self.assertAlmostEqual(local[0]["baseline"], 25, delta=0.5)
        self.assertIn(spike_id, [f["message_id"] for f in level])
        self.assertGreater(len(level), 5)                     # bước nhảy +3 bị z-score theo mức đánh dấu nhiều bản
        self.assertEqual(counts["spikes_in_silver"], [(spike_id, "boot-a")])
        self.assertEqual(counts["readings"], 720 - 120)
        self.assertLess(counts["scored"]["zscore_local"], counts["readings"])   # bản sát lỗ không chấm

    def features(self, rows):
        from batch.correlation_anomaly import sensor_types

        names = sensor_types(CATALOG)
        schema = ("greenhouse_id string, zone_id string, hour_start timestamp, complete boolean, day date, "
                  + ", ".join(f"{s}_mean double, {s}_std double, {s}_coverage double, {s}_n bigint" for s in names))
        data = []
        for gh, zone, hour, complete, base in rows:
            values = []
            for i, _ in enumerate(names):
                values += [base + i, 0.1 * (1 + (base % 3)), 1.0, 360]
            data.append((gh, zone, hour, complete, DAY, *values))
        return self.spark.createDataFrame(data, schema)

    def test_kmeans_flags_the_far_zone_hour(self):
        from batch.correlation_anomaly import B2Config, kmeans_scores

        rng = random.Random(3)
        rows = []
        for h in range(30):
            hour = H + timedelta(hours=h - 20)
            for zone, base in (("z1", 10.0), ("z2", 50.0)):
                rows.append(("gh01", zone, hour, True, base + rng.gauss(0, 0.5)))
        rows.append(("gh01", "z3", H, True, 400.0))           # xa mọi cụm
        rows.append(("gh01", "z4", H, False, 400.0))          # giờ chưa đủ: không chấm
        cfg = B2Config(k_min=2, k_max=3, kmeans_min_rows=10, kmeans_quantile=0.98)
        hours, info = kmeans_scores(self.features(rows), CATALOG, DAY, cfg)
        self.assertEqual(info["status"], "ok")
        self.assertIn(info["k"], (2, 3))
        self.assertEqual(info["skipped"]["incomplete_hour_or_missing_sensor"], 1)
        flagged = [h for h in hours if h["flagged"]]
        # z3 chiếm riêng một cụm nhưng cụm đó quá nhỏ: đo tới tâm cụm lớn gần nhất nên vẫn bị đánh dấu.
        self.assertIn(("gh01", "z3"), [(h["greenhouse_id"], h["zone_id"]) for h in flagged])
        self.assertTrue(info["small_clusters"])
        again, info2 = kmeans_scores(self.features(rows), CATALOG, DAY, cfg)
        self.assertEqual((info2["k"], info2["distance_threshold"]), (info["k"], info["distance_threshold"]))
        too_few, skipped = kmeans_scores(self.features(rows[:5]), CATALOG, DAY, cfg)
        self.assertIsNone(too_few)
        self.assertTrue(skipped["status"].startswith("bỏ qua"))

    def test_correlation_pairwise(self):
        from batch.correlation_anomaly import correlation_rows, sensor_types

        names = sensor_types(CATALOG)
        schema = ("greenhouse_id string, zone_id string, complete boolean, "
                  + ", ".join(f"{s}_mean double" for s in names))
        data = []
        for h in range(24):
            row = {s: float(h * (i + 1)) for i, s in enumerate(names)}
            row["humidity"] = -2.0 * h                  # nghịch hoàn toàn với nhiệt độ
            row["light"] = 5.0                          # hằng: Pearson không xác định
            row["co2"] = None if h % 2 else float(h)    # thiếu nửa số giờ
            data.append(("gh01", "z1", h < 23, *[row[s] for s in names]))
        rows = correlation_rows(self.spark.createDataFrame(data, schema), CATALOG, date(2026, 11, 30), DAY,
                                H.replace(tzinfo=timezone.utc))
        got = {(r["zone_id"], r["sensor_a"], r["sensor_b"]): r for r in rows}
        self.assertEqual(len(rows), 2 * 45)                     # một zone + gộp
        self.assertAlmostEqual(got[("z1", "temperature", "humidity")]["pearson"], -1.0)
        self.assertEqual(got[("z1", "temperature", "humidity")]["n_hours"], 23)   # giờ chưa complete bị bỏ
        self.assertIsNone(got[("z1", "temperature", "light")]["pearson"])
        self.assertEqual(got[("z1", "temperature", "co2")]["n_hours"], 12)
        self.assertAlmostEqual(got[("*", "temperature", "co2")]["pearson"], 1.0)


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class RunDayTest(unittest.TestCase):
    """run_day trên lake tạm: silver + ground truth giả, ghi gold và báo cáo, chạy lại cho cùng kết quả."""

    @classmethod
    def setUpClass(cls):
        cls.spark = (SparkSession.builder.master("local[2]").appName("b2-run-day-test")
                     .config("spark.sql.session.timeZone", "UTC")
                     .config("spark.sql.shuffle.partitions", "2")
                     .config("spark.ui.enabled", "false")
                     .getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.uri = f"file://{self.tmp}/iot"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_lake(self):
        from pyspark.sql import functions as F

        rng = random.Random(5)
        noise = [rng.gauss(0, 0.1) for _ in range(3000)]
        spike_t = H + timedelta(seconds=5 * 900)
        rows = (series("gh01-z1-temperature", H, 7200, 5,
                       lambda i: 25 + noise[i] + (5.0 if i == 900 else 0.0) + (4.0 if i == 1200 else 0.0))
                + series("gh01-water_level", H, 7200, 10, lambda i: 80 + noise[i]))
        silver = (self.spark.createDataFrame(rows, SILVER_SCHEMA)
                  .withColumn("date", F.to_date("event_time")))
        silver.write.partitionBy("date", "greenhouse_id").parquet(f"{self.uri}/silver/sensor_readings")
        spike_mid = f"gh01-z1-temperature@{spike_t.timestamp():.3f}"
        gt_schema = ("fault_id string, fault string, phase string, trigger string, run_id string, boot_id string, "
                     "greenhouse_id string, zone_id string, sensor_type string, device_ids array<string>, "
                     "message_ids array<string>, start_time timestamp, end_time timestamp, expected array<string>, "
                     "details string, quality string, date date")
        gt = [("f-spike", "spike", "instant", "random", "boot-a", "boot-a", "gh01", "z1", "temperature",
               ["gh01-z1-temperature"], [spike_mid], spike_t, spike_t, ["zscore"],
               '{"extreme":false,"delta":5.0}', "valid", spike_t.date()),
              # Bản trùng at-least-once của cùng nhãn.
              ("f-spike", "spike", "instant", "random", "boot-a", "boot-a", "gh01", "z1", "temperature",
               ["gh01-z1-temperature"], [spike_mid], spike_t, spike_t, ["zscore"],
               '{"extreme":false,"delta":5.0}', "valid", spike_t.date())]
        self.spark.createDataFrame(gt, gt_schema).write.partitionBy("date").parquet(f"{self.uri}/bronze/ground_truth")
        return spike_mid

    def test_run_day_writes_gold_and_is_repeatable(self):
        from batch.correlation_anomaly import B2Config, run_day
        from common import lake

        spike_mid = self.write_lake()
        cfg = B2Config(window_days=1)
        computed_at = H + timedelta(hours=4)
        report = run_day(self.spark, CATALOG, self.uri, DAY, cfg, False, "iot", "1.3.0", computed_at)
        self.assertTrue(report["is_partial"])
        self.assertEqual(report["kmeans"]["status"][:6], "bỏ qua")          # quá ít zone-giờ
        self.assertEqual(report["ground_truth"]["in_range_spikes_in_silver_scope"], 1)
        spike = report["evaluation"]["points"]["zscore_local"]["spike"]
        self.assertEqual((spike["positives"], spike["detected"]), (1, 1))
        # Bản +4 ở i = 1200 không có nhãn: cờ sai, precision 1/2.
        self.assertEqual((spike["flags"], spike["flags_matched"], spike["precision"]), (2, 1, 0.5))
        self.assertEqual(report["evaluation"]["realtime_status"], "tắt (--no-realtime)")
        self.assertEqual(report["written"]["correlation"], 5 * 45)          # 4 zone của gh01 + gộp

        anomalies = self.spark.read.parquet(lake.gold_path(self.uri, "anomalies"))
        local = {r["message_id"]: r for r in anomalies.filter("method = 'zscore_local'").collect()}
        self.assertEqual(local[spike_mid]["gt_match"], "event_id")
        self.assertEqual(local[spike_mid]["gt_fault_id"], "f-spike")
        self.assertEqual([r["gt_match"] for m, r in local.items() if m != spike_mid], [None])
        evaluation = {(r["method"], r["target"]): r for r in
                      self.spark.read.parquet(lake.gold_path(self.uri, "anomaly_evaluation")).collect()}
        self.assertEqual(evaluation[("zscore_local", "spike")]["recall"], 1.0)
        features = self.spark.read.parquet(lake.gold_path(self.uri, "hourly_features"))
        # Giờ thứ hai chưa complete: chưa thấy dữ liệu nào sau nó (covered_s tính tới event time mới nhất).
        self.assertEqual([r["covered_s"] for r in features.filter("zone_id = 'z1'").orderBy("hour_start").collect()],
                         [3600, 3595])
        saved = json.loads(lake.read_text(self.spark, lake.b2_report_path(self.uri, DAY.isoformat())))
        self.assertEqual(saved["evaluation"]["points"]["zscore_local"]["spike"]["detected"], 1)

        ids = sorted(r["anomaly_id"] for r in anomalies.collect())
        again = run_day(self.spark, CATALOG, self.uri, DAY, cfg, False, "iot", "1.3.0", computed_at)
        anomalies = self.spark.read.parquet(lake.gold_path(self.uri, "anomalies"))
        self.assertEqual(sorted(r["anomaly_id"] for r in anomalies.collect()), ids)
        self.assertEqual(again["evaluation"]["points"], report["evaluation"]["points"])
        self.assertEqual(self.spark.read.parquet(lake.gold_path(self.uri, "anomaly_evaluation")).count(),
                         len(evaluation))


if __name__ == "__main__":
    unittest.main()
