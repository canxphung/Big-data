"""B3 (ADR-0012), phần không cần Spark: chia tập theo ngày và biên của từng tập, metrics từ tổng, version, cột gold
theo catalog, feature không chứa nhãn hay cột chỉ dùng để đánh giá."""
import json
import math
import pathlib
import sys
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

from batch import train_soil_moisture as b3  # noqa: E402

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
DAYS = [date(2026, 11, 17) + timedelta(days=i) for i in range(14)]


class SplitTest(unittest.TestCase):
    def test_days_in_time_order(self):
        s = b3.split_days(reversed(DAYS), 0.2, 0.15)
        self.assertEqual([len(s[k]) for k in b3.SPLITS], [9, 2, 3])
        self.assertEqual(s["train"] + s["validation"] + s["test"], DAYS)   # không xáo trộn, không trùng
        self.assertEqual(s["test"][-1], DAYS[-1])

    def test_thirty_days_leave_fourteen_for_training(self):
        days = [DAYS[0] + timedelta(days=i) for i in range(30)]
        s = b3.split_days(days, 0.2, 0.15)
        self.assertEqual([len(s[k]) for k in b3.SPLITS], [19, 5, 6])

    def test_too_few_days(self):
        self.assertEqual([len(v) for v in b3.split_days(DAYS[:3], 0.2, 0.15).values()], [1, 1, 1])
        with self.assertRaises(ValueError):
            b3.split_days(DAYS[:2], 0.2, 0.15)

    def test_bounds_are_local_midnights(self):
        bounds = b3.split_bounds(b3.split_days(DAYS, 0.2, 0.15), "Asia/Ho_Chi_Minh")
        self.assertEqual(bounds["train"][0], datetime(2026, 11, 16, 17, tzinfo=timezone.utc))
        self.assertEqual(bounds["train"][1], bounds["validation"][0])
        self.assertEqual(bounds["validation"][1], bounds["test"][0])
        self.assertEqual(bounds["test"][1], datetime(2026, 11, 30, 17, tzinfo=timezone.utc))
        # Biên ngày địa phương trùng biên bin 5 phút (lệch giờ nguyên).
        self.assertEqual(int(bounds["test"][0].timestamp()) % b3.BIN_S, 0)


class MetricsTest(unittest.TestCase):
    def test_metrics_from_sums(self):
        y, p = [1.0, 2.0, 3.0, 6.0], [1.5, 2.0, 2.0, 5.0]
        m = b3.regression_metrics(len(y), sum(y), sum(v * v for v in y), sum((a - b) ** 2 for a, b in zip(p, y)),
                                  sum(abs(a - b) for a, b in zip(p, y)))
        mean = sum(y) / len(y)
        self.assertAlmostEqual(m["rmse"], math.sqrt(2.25 / 4))
        self.assertAlmostEqual(m["mae"], 2.5 / 4)
        self.assertAlmostEqual(m["r2"], 1 - 2.25 / sum((v - mean) ** 2 for v in y))
        self.assertEqual(b3.regression_metrics(0, 0, 0, 0, 0)["rmse"], None)
        self.assertIsNone(b3.regression_metrics(2, 4.0, 8.0, 0.5, 1.0)["r2"])   # nhãn hằng: R² không xác định

    def test_groups_combine_by_sums_not_by_averaging_rates(self):
        def group(zone, pump, y, preds):
            g = {"greenhouse_id": "gh01", "zone_id": zone, "pump_window": pump, "n": len(y), "sum_y": sum(y),
                 "sum_y2": sum(v * v for v in y)}
            for m in b3.MODELS:
                g[f"sse_{m}"] = sum((a - b) ** 2 for a, b in zip(preds[m], y))
                g[f"sae_{m}"] = sum(abs(a - b) for a, b in zip(preds[m], y))
            return g

        same = lambda vals: {m: vals for m in b3.MODELS}  # noqa: E731
        g1 = group("z1", False, [1.0, 2.0], {**same([1.0, 2.0]), "persistence": [2.0, 3.0]})
        g2 = group("z2", True, [10.0, 20.0, 30.0], {**same([11.0, 20.0, 30.0]), "persistence": [10.0, 10.0, 10.0]})
        overall = b3.summarize_errors([g1, g2], lambda g: "all")["all"]
        self.assertEqual(overall["gbt"]["rows"], 5)
        self.assertAlmostEqual(overall["gbt"]["rmse"], math.sqrt(1 / 5))
        self.assertAlmostEqual(overall["persistence"]["rmse"], math.sqrt((1 + 1 + 0 + 100 + 400) / 5))
        self.assertAlmostEqual(overall["gbt"]["rmse_gain_vs_persistence"],
                               1 - math.sqrt(1 / 5) / math.sqrt(502 / 5))
        self.assertEqual(overall["persistence"]["rmse_gain_vs_persistence"], 0.0)
        by_regime = b3.summarize_errors([g1, g2], lambda g: g["pump_window"])
        self.assertEqual(by_regime[False]["gbt"]["rmse"], 0.0)


class ContractTest(unittest.TestCase):
    def test_features_5m_columns_follow_catalog(self):
        cols = b3.features_5m_columns(CATALOG)
        self.assertEqual(cols[:3], ["greenhouse_id", "zone_id", "bin_start"])
        self.assertEqual(cols[3:5], ["temperature_mean", "temperature_n"])
        self.assertEqual(cols[-3:], ["water_flow_on_n", "computed_at", "day"])
        self.assertEqual(len(cols), 3 + 2 * len(CATALOG["sensors"]) + 3)

    def test_flow_threshold_from_catalog(self):
        self.assertEqual(b3.flow_threshold(CATALOG), 0.5)

    def test_features_never_include_label_or_evaluation_columns(self):
        self.assertNotIn("label", b3.FEATURE_COLUMNS)
        self.assertNotIn("pump_window", b3.FEATURE_COLUMNS)
        self.assertFalse(any(c.startswith("target") for c in b3.FEATURE_COLUMNS))
        self.assertEqual(len(set(b3.FEATURE_COLUMNS)), len(b3.FEATURE_COLUMNS))
        self.assertTrue(set(b3.CONTEXT_SENSORS) <= {s["sensor_type"] for s in CATALOG["sensors"]})
        self.assertEqual(b3.MODELS, ("persistence",) + b3.TRAINED_MODELS)
        self.assertEqual(set(b3.GRIDS), set(b3.TRAINED_MODELS))
        self.assertEqual(b3.PREDICTION_COLUMNS[5:9], b3.MODELS)

    def test_version_is_deterministic_and_tracks_inputs(self):
        cfg, code = b3.B3Config(), {"train_soil_moisture.py": "abc"}
        v = b3.model_version(DAYS[-1], "hash", cfg, b3.GRIDS, code)
        self.assertTrue(v.startswith("20261130-"))
        self.assertEqual(v, b3.model_version(DAYS[-1], "hash", cfg, b3.GRIDS, code))
        self.assertNotEqual(v, b3.model_version(DAYS[-1], "hash2", cfg, b3.GRIDS, code))
        self.assertNotEqual(v, b3.model_version(DAYS[-1], "hash", replace(cfg, seed=7), b3.GRIDS, code))
        self.assertNotEqual(v, b3.model_version(DAYS[-1], "hash", cfg, b3.GRIDS, {"train_soil_moisture.py": "x"}))

    def test_config_from_env(self):
        cfg = b3.B3Config.from_env({"B3_SEED": "7", "B3_LOOKBACK_S": "3600"})
        self.assertEqual((cfg.seed, cfg.lookback_s), (7, 3600))
        self.assertEqual(b3.B3Config.from_env({}).min_days_with_data, 14)
        for bad in ({"B3_LOOKBACK_S": "1000"}, {"B3_LOOKBACK_S": "1800"}, {"B3_TEST_FRACTION": "0.9"},
                    {"B3_WINDOW_DAYS": "2"}, {"B3_MIN_DAYS_WITH_DATA": "2"}):
            with self.assertRaises(ValueError):
                b3.B3Config.from_env(bad)


if __name__ == "__main__":
    unittest.main()
