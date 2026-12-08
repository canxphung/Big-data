"""B3 (ADR-0012) trên Spark: gold/features_5m (bin 5 phút, mực nước join theo nhà kính, đếm bản có nước), mẫu dự báo
(nhãn đúng bin t + 30 phút khi thiếu bin, lag theo thời gian, không dùng dữ liệu tương lai, purge ở biên tập), và một
lần `train()` trên lake tạm (model, dự báo, báo cáo; chạy lại cho cùng version và cùng metrics).

Cần pyspark; chạy trong image Spark:
    docker run --rm -v "$PWD":/repo:ro -w /repo da_cnpm_242-spark:local \\
        python3 -m unittest discover -s bigdata/tests -p 'test_spark*.py' -v
"""
import json
import pathlib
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
TZ = "Asia/Ho_Chi_Minh"
DAYS = [date(2026, 11, 17), date(2026, 11, 18), date(2026, 11, 19)]
T0 = datetime(2026, 11, 16, 17, 0, tzinfo=timezone.utc)   # 00:00 ngày 17/11 giờ VN
SILVER_SCHEMA = ("greenhouse_id string, zone_id string, sensor_type string, device_id string, message_id string, "
                 "boot_id string, event_time timestamp, value double")


def reading(device, t, value):
    parts = device.split("-")
    zone, sensor = (parts[1], parts[2]) if len(parts) == 3 else ("_greenhouse", parts[1])
    return (parts[0], zone, sensor, device, f"{device}@{t.timestamp():.3f}", "boot-a", t, float(value))


def per_bin_silver(bins, missing=(), irrigating=()):
    """Một bản soil_moisture (= 30 + 0,01·i) và một bản water_flow mỗi bin i; bỏ hẳn các bin `missing`."""
    rows = []
    for i in range(bins):
        if i in missing:
            continue
        t = T0 + timedelta(seconds=300 * i + 1)
        rows.append(reading("gh01-z1-soil_moisture", t, 30 + 0.01 * i))
        rows.append(reading("gh01-z1-water_flow", t, 8.0 if i in irrigating else 0.0))
    return rows


def simulated_silver(days):
    """Độ ẩm đất giảm ban ngày, bơm bật dưới 30 % tới 60 %; mỗi phút một bản soil_moisture, water_flow, temperature."""
    rows, moisture, pump = [], 45.0, False
    for minute in range(days * 1440):
        t = T0 + timedelta(minutes=minute, seconds=7)
        local_hour = (minute // 60 + 7) % 24
        sun = max(0.0, 1 - abs(local_hour + (minute % 60) / 60 - 12) / 6)
        if not pump and moisture < 30:
            pump = True
        if pump and moisture > 60:
            pump = False
        moisture += (1.5 if pump else 0.0) - 0.12 * sun
        rows += [reading("gh01-z1-soil_moisture", t, round(moisture + 0.1 * ((minute * 7919) % 11 - 5) / 5, 1)),
                 reading("gh01-z1-water_flow", t, 8.0 if pump else 0.0),
                 reading("gh01-z1-temperature", t, 24 + 8 * sun)]
    return rows


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class ForecastSparkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spark = (SparkSession.builder.master("local[2]").appName("b3-test")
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

    def features(self, rows):
        from batch.train_soil_moisture import bin_stats, features_5m

        return features_5m(bin_stats(self.frame(rows), CATALOG), CATALOG, T0 + timedelta(days=10))

    def examples(self, features, lookback_s=3600):
        from batch.train_soil_moisture import B3Config, build_examples, split_bounds, split_days

        cfg = B3Config(lookback_s=lookback_s)
        splits = split_days(DAYS, cfg.test_fraction, cfg.validation_fraction)
        out = build_examples(features, cfg, splits, split_bounds(splits, TZ), TZ)
        return {int((r["bin_start"].replace(tzinfo=timezone.utc) - T0).total_seconds()) // 300: r
                for r in out.filter(out.zone_id == "z1").collect()}

    def test_features_5m_bins_grid_and_flow_count(self):
        from batch.train_soil_moisture import features_5m_columns

        rows = ([reading("gh01-z1-soil_moisture", T0 + timedelta(seconds=10 * i), 40 + (i % 2)) for i in range(60)]
                + [reading("gh01-z1-water_flow", T0 + timedelta(seconds=2 * i), 8.0 if i < 75 else 0.2)
                   for i in range(150)]
                + [reading("gh01-water_level", T0 + timedelta(seconds=10 * i), 70.0) for i in range(30)])
        out = self.features(rows)
        self.assertEqual(out.columns, features_5m_columns(CATALOG))
        got = {(r["zone_id"], r["bin_start"].replace(tzinfo=timezone.utc)): r for r in out.collect()}
        self.assertEqual(sorted(z for z, b in got if b == T0), ["z1", "z2", "z3", "z4"])
        z1 = got[("z1", T0)]
        self.assertEqual((z1["soil_moisture_n"], z1["soil_moisture_mean"]), (30, 40.5))
        self.assertEqual((z1["water_flow_n"], z1["water_flow_on_n"]), (150, 75))
        self.assertEqual((z1["water_level_n"], z1["water_level_mean"]), (30, 70.0))   # join theo nhà kính
        self.assertEqual(z1["day"], DAYS[0])
        second = got[("z1", T0 + timedelta(minutes=5))]
        self.assertEqual((second["soil_moisture_n"], second["water_level_n"]), (30, 0))
        self.assertIsNone(second["water_level_mean"])                               # thiếu: null, không điền 0
        z3 = got[("z3", T0)]
        self.assertEqual((z3["soil_moisture_n"], z3["soil_moisture_mean"]), (0, None))

    def test_label_and_lags_by_time_not_by_row(self):
        bins = 3 * 288
        ex = self.examples(self.features(per_bin_silver(bins, missing={100, 203})))
        value = lambda i: round(30 + 0.01 * i, 6)  # noqa: E731
        r = ex[50]
        self.assertEqual(r["status"], "ok")
        self.assertAlmostEqual(r["label"], value(56))
        for column, i in (("soil_moisture_lag_5m", 49), ("soil_moisture_lag_15m", 47), ("soil_moisture_lag_30m", 44)):
            self.assertAlmostEqual(r[column], value(i))
        self.assertAlmostEqual(r["soil_moisture_delta_30m"], value(50) - value(44))
        # Thiếu bin 100: bin 96 có nhãn đúng bin 102 (lead(6) theo dòng sẽ lấy bin 103), bin 94 mất nhãn.
        self.assertAlmostEqual(ex[96]["label"], value(102))
        self.assertEqual((ex[94]["status"], ex[94]["label"]), ("no_label", None))
        self.assertIsNone(ex[101]["soil_moisture_lag_5m"])
        self.assertIsNone(ex[103]["soil_moisture_lag_15m"])
        self.assertAlmostEqual(ex[103]["soil_moisture_lag_5m"], value(102))
        self.assertNotIn(100, ex)

    def test_features_use_only_the_past(self):
        from pyspark.sql import functions as F

        rows = per_bin_silver(3 * 288, irrigating=set(range(320, 326)))
        full = self.features(rows)
        cut = T0 + timedelta(seconds=300 * 330)
        truncated = full.filter(F.col("bin_start") <= F.lit(cut))
        a, b = self.examples(full), self.examples(truncated)
        from batch.train_soil_moisture import FEATURE_COLUMNS

        for i in (318, 324, 330):
            self.assertEqual({c: a[i][c] for c in FEATURE_COLUMNS}, {c: b[i][c] for c in FEATURE_COLUMNS}, i)
        self.assertIsNotNone(a[330]["label"])
        self.assertIsNone(b[330]["label"])

    def test_pump_features_and_evaluation_window(self):
        ex = self.examples(self.features(per_bin_silver(3 * 288, irrigating={400, 401, 402, 403})))
        self.assertEqual(ex[401]["pump_fraction_5m"], 1.0)
        self.assertAlmostEqual(ex[405]["pump_fraction_30m"], 4 / 6)
        self.assertEqual(ex[405]["minutes_since_irrigation"], 10.0)
        self.assertEqual(ex[403]["minutes_since_irrigation"], 0.0)
        self.assertEqual(ex[399]["minutes_since_irrigation"], 60.0)        # chưa thấy lần tưới nào trong 1 giờ: trần
        self.assertEqual(ex[403 + 12]["minutes_since_irrigation"], 60.0)   # quá trần
        self.assertTrue(ex[394]["pump_window"])                            # tưới trong 30 phút tới (chỉ để đánh giá)
        self.assertFalse(ex[393]["pump_window"])
        self.assertTrue(ex[408]["pump_window"])
        self.assertFalse(ex[409]["pump_window"])

    def test_purge_at_split_boundaries(self):
        ex = self.examples(self.features(per_bin_silver(3 * 288)), lookback_s=3600)
        # Mỗi ngày một tập (1/1/1). Ngày đầu: lịch sử 1 giờ → bin 12 là dòng đầu; nhãn phải xong trước 00:00.
        self.assertEqual([ex[i]["split"] for i in (0, 288, 576)], ["train", "validation", "test"])
        self.assertEqual((ex[11]["status"], ex[12]["status"]), ("purged", "ok"))
        self.assertEqual((ex[281]["status"], ex[282]["status"]), ("ok", "purged"))   # 281·5 + 35 phút = 24:00
        self.assertEqual((ex[288 + 11]["status"], ex[288 + 12]["status"]), ("purged", "ok"))
        self.assertEqual(ex[287]["status"], "purged")
        ok = {s: sum(1 for r in ex.values() if r["split"] == s and r["status"] == "ok")
              for s in ("train", "validation", "test")}
        self.assertEqual(ok, {"train": 270, "validation": 270, "test": 270})

    def test_fresh_lake_is_insufficient_data_not_an_error(self):
        """Lake mới (A06-06): silver chưa có file, hoặc chỉ có ngày ngoài cửa sổ → insufficient_data, không lỗi
        UNABLE_TO_INFER_SCHEMA/PATH_NOT_FOUND, và không để lại gold/features_5m rỗng."""
        from pyspark.sql import functions as F

        from batch.train_soil_moisture import B3Config, train
        from common import lake

        cfg = B3Config(lookback_s=3600, min_days_with_data=3)
        tmp = tempfile.mkdtemp()
        try:
            uri = f"file://{tmp}/iot"
            silver = pathlib.Path(tmp, "iot", "silver", "sensor_readings")
            silver.mkdir(parents=True)          # như init-lake.sh + một lần ghi rỗng: thư mục có, không có parquet
            (silver / "_SUCCESS").touch()
            empty = train(self.spark, CATALOG, uri, DAYS, cfg, "1.5.0")
            self.assertEqual((empty["status"], empty["days_with_data"], empty["required"]),
                             ("insufficient_data", [], 3))

            later = [r[:6] + (r[6] + timedelta(days=10), r[7]) for r in per_bin_silver(12)]
            (self.frame(later).withColumn("date", F.to_date("event_time"))
             .write.mode("overwrite").partitionBy("date", "greenhouse_id").parquet(f"{uri}/silver/sensor_readings"))
            outside = train(self.spark, CATALOG, uri, DAYS, cfg, "1.5.0")
            self.assertEqual((outside["status"], outside["days_with_data"]), ("insufficient_data", []))
            self.assertFalse(lake.has_files(self.spark, lake.gold_path(uri, "features_5m")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_train_writes_models_predictions_and_is_repeatable(self):
        from pyspark.ml import PipelineModel
        from pyspark.sql import functions as F

        from batch.train_soil_moisture import B3Config, build_examples, split_bounds, split_days, train

        tmp = tempfile.mkdtemp()
        try:
            uri = f"file://{tmp}/iot"
            (self.frame(simulated_silver(3)).withColumn("date", F.to_date("event_time"))
             .write.partitionBy("date", "greenhouse_id").parquet(f"{uri}/silver/sensor_readings"))
            grids = {"linear_regression": ({"regParam": 0.0}, {"regParam": 0.1}),
                     "random_forest": ({"numTrees": 5, "maxDepth": 4},), "gbt": ({"maxIter": 10, "maxDepth": 3},)}
            cfg = B3Config(lookback_s=3600, min_days_with_data=3)
            short = train(self.spark, CATALOG, uri, DAYS, B3Config(lookback_s=3600, min_days_with_data=4), "1.5.0",
                          grids=grids)
            self.assertEqual((short["status"], len(short["days_with_data"]), short["required"]),
                             ("insufficient_data", 3, 4))
            report = train(self.spark, CATALOG, uri, DAYS, cfg, "1.5.0", grids=grids,
                           computed_at=datetime(2026, 12, 7, tzinfo=timezone.utc))
            self.assertEqual({k: v["days"] for k, v in report["split"].items()},
                             {"train": ["2026-11-17"], "validation": ["2026-11-18"], "test": ["2026-11-19"]})
            self.assertEqual(report["features"]["dropped_all_missing_in_train"],
                             ["humidity", "light", "co2", "soil_temperature", "soil_ec"])
            self.assertEqual(report["source"]["silver_rows"], 3 * 3 * 1440)
            self.assertEqual(len(report["tuning"]["grids"]["linear_regression"]), 2)
            test_rows = report["split"]["test"]["rows_used"]
            self.assertGreater(test_rows, 250)
            preds = self.spark.read.parquet(f"{report['model_path']}/predictions")
            self.assertEqual(preds.count(), test_rows)
            self.assertEqual(preds.filter(F.col("day") != F.lit(DAYS[2])).count(), 0)
            overall = report["test"]["overall"]
            self.assertEqual({m: overall[m]["rows"] for m in overall}, {m: test_rows for m in overall})
            # Có tưới nên giữ nguyên giá trị sai lớn; hồi quy tuyến tính trên độ dốc và tỷ lệ bơm đã tốt hơn.
            self.assertLess(overall["linear_regression"]["rmse"], overall["persistence"]["rmse"])
            loaded = PipelineModel.load(f"{report['model_path']}/gbt")
            self.assertEqual(loaded.stages[-2].getNumTrees, 10)
            # Model học Δ; Pipeline đã lưu trả thẳng giá trị dự báo = độ ẩm hiện tại + Δ.
            splits = split_days(DAYS, cfg.test_fraction, cfg.validation_fraction)
            examples = build_examples(self.spark.read.parquet(f"{uri}/gold/features_5m"), cfg, splits,
                                      split_bounds(splits, TZ), TZ)
            sample = {r["bin_start"]: r["gbt"] for r in preds.orderBy("bin_start").limit(5).collect()}
            rescored = loaded.transform(examples.filter((F.col("zone_id") == "z1")
                                                        & F.col("bin_start").isin(list(sample)))).collect()
            self.assertEqual(len(rescored), 5)
            for r in rescored:
                self.assertAlmostEqual(r["gbt"], sample[r["bin_start"]], places=9)
            stored = json.loads(pathlib.Path(report["model_path"].replace("file://", ""), "report.json").read_text())
            self.assertEqual(stored["dataset"], report["dataset"])

            again = train(self.spark, CATALOG, uri, DAYS, cfg, "1.5.0", grids=grids,
                          computed_at=datetime(2026, 12, 8, tzinfo=timezone.utc))
            self.assertEqual(again["model_version"], report["model_version"])
            self.assertEqual(again["dataset"], report["dataset"])
            self.assertEqual(again["test"]["overall"], report["test"]["overall"])
            self.assertEqual(self.spark.read.parquet(f"{uri}/gold/features_5m").count(), 3 * 288 * 4)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
