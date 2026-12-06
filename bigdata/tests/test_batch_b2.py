"""B2 (ADR-0010), phần không cần Spark: dựng nhãn từ ground truth, khớp cờ/cảnh báo với nhãn, đếm precision/recall,
cột gold theo catalog, lịch B2 trong scheduler."""
import json
import pathlib
import sys
import unittest
from datetime import date, datetime
from datetime import time as dtime
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

from batch import anomaly_eval as ev  # noqa: E402
from batch.correlation_anomaly import (HOURLY_KEY_COLUMNS, HOURLY_STATS, B2Config, evaluation_rows,  # noqa: E402
                                       hourly_columns, kmeans_columns, sensor_pairs, sensor_params, window_days)
from batch.scheduler import Plan, b2_command  # noqa: E402

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
T0 = 1_796_547_600.0  # 2026-12-06T08:00:00Z
NODE = [f"gh01-z1-{s}" for s in ("temperature", "humidity", "light", "soil_moisture", "co2", "soil_temperature",
                                 "soil_ph", "soil_ec", "water_flow")]


def gt(fault_id, fault, phase, start, end=None, boot="boot-a", zone="z1", sensor=None, devices=None, messages=(),
       expected=(), details=None):
    return {"fault_id": fault_id, "fault": fault, "phase": phase, "boot_id": boot, "greenhouse_id": "gh01",
            "zone_id": zone, "sensor_type": sensor, "device_ids": list(devices or []), "message_ids": list(messages),
            "start": start, "end": end, "expected": list(expected), "details": json.dumps(details or {})}


BOOTS = {"boot-a": (T0 - 600, T0 + 3000), "boot-b": (T0 + 3020, T0 + 7200)}


class LabelTest(unittest.TestCase):
    def test_labels_keyed_by_boot_and_fault(self):
        rows = [gt("f-1", "spike", "instant", T0, T0, devices=["gh01-z1-temperature"], messages=["m1"],
                   expected=["zscore"]),
                # Cùng fault_id ở lượt sau (simulator cũ lặp lại dãy fault_id): là nhãn khác.
                gt("f-1", "spike", "instant", T0 + 4000, T0 + 4000, boot="boot-b", devices=["gh01-z2-co2"],
                   messages=["m2"], expected=["zscore"])]
        labels = ev.build_labels(rows, BOOTS)
        self.assertEqual([l["message_ids"] for l in labels], [["m1"], ["m2"]])
        self.assertEqual(len({l["key"] for l in labels}), 2)

    def test_episode_end_from_end_record_or_run_end(self):
        rows = [gt("d-1", "dropout", "start", T0, None, devices=NODE, expected=["device_silent"],
                   details={"silent_expected": NODE[:3]}),
                gt("d-1", "dropout", "end", T0, T0 + 180, devices=NODE, expected=["device_silent"],
                   details={"suppressed": 40}),
                # Lượt boot-a dừng giữa chừng: kết thúc lúc lượt đó dừng (đã có lượt sau).
                gt("s-1", "stuck", "start", T0 + 2900, None, sensor="humidity", devices=["gh01-z1-humidity"],
                   expected=["stuck_sensor"]),
                # Lượt đang chạy: chưa kết thúc.
                gt("s-2", "stuck", "start", T0 + 5000, None, boot="boot-b", sensor="humidity",
                   devices=["gh01-z1-humidity"], expected=["stuck_sensor"])]
        labels = {l["fault_id"]: l for l in ev.build_labels(rows, BOOTS)}
        self.assertEqual(labels["d-1"]["end"], T0 + 180)
        self.assertEqual(labels["d-1"]["details"], {"silent_expected": NODE[:3], "suppressed": 40})
        self.assertEqual((labels["s-1"]["end"], labels["s-1"]["end_inferred"]), (T0 + 3000, True))
        self.assertIsNone(labels["s-2"]["end"])
        self.assertEqual(ev.labeled_boots(labels.values()), {"boot-a", "boot-b"})


class PointMatchTest(unittest.TestCase):
    def setUp(self):
        self.labels = ev.build_labels([
            gt("sp", "spike", "instant", T0, T0, devices=["gh01-z1-temperature"], messages=["m-spike"],
               expected=["zscore"]),
            gt("lk", "leak", "start", T0 + 600, None, devices=NODE, expected=["leak"]),
            gt("lk", "leak", "end", T0 + 600, T0 + 900, devices=NODE, expected=["leak"])], BOOTS)

    def test_event_id_then_interval_then_false_positive(self):
        flags = [{"message_id": "m-spike", "device_id": "gh01-z1-temperature", "event_time": T0},
                 {"message_id": "x1", "device_id": "gh01-z1-water_flow", "event_time": T0 + 1000},  # end + 100 s
                 {"message_id": "x2", "device_id": "gh01-z1-temperature", "event_time": T0 + 700},  # leak ≠ nhiệt độ
                 {"message_id": "x3", "device_id": "gh01-z1-water_flow", "event_time": T0 + 1100}]  # quá tolerance
        out = ev.match_points(flags, self.labels)
        self.assertEqual([(f["gt_fault"], f["gt_match"]) for f in out],
                         [("spike", "event_id"), ("leak", "interval"), (None, None), (None, None)])
        summary = ev.point_summary(out, {"m-spike", "m-missed"})
        self.assertEqual((summary["spike"]["detected"], summary["spike"]["positives"]), (1, 2))
        self.assertEqual(summary["spike"]["precision"], 0.25)
        self.assertEqual(summary["spike"]["recall"], 0.5)
        self.assertEqual(summary["any_label"]["precision"], 0.5)
        self.assertIsNone(summary["any_label"]["recall"])
        self.assertEqual(summary["flags_by_fault"], {"-": 2, "leak": 1, "spike": 1})

    def test_scores_are_none_without_denominator(self):
        self.assertEqual(ev.scores(0, 0, 0, 0), {"precision": None, "recall": None, "f1": None, "fpr": None})
        s = ev.scores(3, 4, 3, 6, negatives=10)
        self.assertEqual((s["precision"], s["recall"], s["fpr"]), (0.75, 0.5, 0.1))
        self.assertAlmostEqual(s["f1"], 0.6)


class HourMatchTest(unittest.TestCase):
    def test_zone_hours_with_scope_and_tank_node(self):
        hour = 3600.0
        labels = ev.build_labels([
            gt("st", "stuck", "start", T0 + 1800, None, sensor="humidity", devices=["gh01-z1-humidity"],
               expected=["stuck_sensor"]),
            gt("st", "stuck", "end", T0 + 1800, T0 + 2700, sensor="humidity", devices=["gh01-z1-humidity"],
               expected=["stuck_sensor"]),
            # Node bồn nước (zone null): mọi zone của nhà kính.
            gt("dt", "dropout", "start", T0 + hour + 60, None, zone=None, devices=["gh01-water_level"],
               expected=["device_silent"]),
            gt("dt", "dropout", "end", T0 + hour + 60, T0 + hour + 240, zone=None, devices=["gh01-water_level"],
               expected=["device_silent"])], BOOTS)
        hours = [{"greenhouse_id": "gh01", "zone_id": "z1", "hour_start": T0, "flagged": True},       # TP stuck
                 {"greenhouse_id": "gh01", "zone_id": "z2", "hour_start": T0, "flagged": True},       # FP
                 {"greenhouse_id": "gh01", "zone_id": "z2", "hour_start": T0 + hour, "flagged": False},  # FN tank
                 {"greenhouse_id": "gh01", "zone_id": "z1", "hour_start": T0 + hour, "flagged": False},  # FN tank
                 {"greenhouse_id": "gh01", "zone_id": "z3", "hour_start": T0 - hour, "flagged": False},  # ngoài phạm vi
                 {"greenhouse_id": "gh02", "zone_id": "z1", "hour_start": T0, "flagged": False}]  # TN
        scope = ev.intervals_of(BOOTS, {"boot-a", "boot-b"})
        out = ev.hour_summary(hours, labels, scope, T0 + 7200)
        self.assertEqual((out["tp"], out["fp"], out["fn"], out["tn"], out["out_of_scope"]), (1, 1, 2, 1, 1))
        self.assertEqual(out["per_fault"]["dropout"], {"positives": 2, "detected": 0})
        self.assertEqual(out["per_fault"]["stuck"], {"positives": 1, "detected": 1})
        self.assertEqual((out["precision"], out["recall"], out["fpr"]), (0.5, 1 / 3, 0.5))
        self.assertEqual(ev.hour_label(hours[0], labels, T0 + 7200)["fault_id"], "st")


class AlertMatchTest(unittest.TestCase):
    def setUp(self):
        self.labels = ev.build_labels([
            gt("oor", "spike", "instant", T0, T0, devices=["gh01-z1-light"], messages=["m"],
               expected=["out_of_range", "invalid:out_of_range"], details={"extreme": True}),
            gt("dr", "dropout", "start", T0 + 600, None, devices=NODE, expected=["device_silent"],
               details={"silent_expected": ["gh01-z1-temperature", "gh01-z1-soil_ph"]}),
            gt("dr", "dropout", "end", T0 + 600, T0 + 780, devices=NODE, expected=["device_silent"]),
            gt("pf", "pump_fault", "start", T0 + 1200, None, devices=NODE, expected=["pump_no_flow"]),
            gt("pf", "pump_fault", "end", T0 + 1200, T0 + 1500, devices=NODE, expected=["pump_no_flow"])], BOOTS)
        self.scope = ev.intervals_of(BOOTS, {"boot-a"})

    def alert(self, alert_id, device, rule, started, resolved=None):
        return {"alert_id": alert_id, "device_id": device, "rule": rule, "started_at": started, "resolved_at": resolved}

    def test_matching_rules(self):
        alerts = [
            self.alert("a1", "gh01-z1-light", "out_of_range", T0, T0 + 5),
            # soil_ph chu kỳ 60 s: lần cuối thấy trước lúc lỗi bắt đầu 70 s, im lặng kéo dài qua lỗi → khớp.
            self.alert("a2", "gh01-z1-soil_ph", "device_silent", T0 + 530, T0 + 800),
            # Cảm biến của node nhưng không trong silent_expected: vẫn do dropout (precision), không vào recall.
            self.alert("a3", "gh01-z1-soil_ec", "device_silent", T0 + 560, T0 + 800),
            # Luật bơm: started_at là đầu cửa sổ 60 s, trước lúc lỗi bắt đầu.
            self.alert("a4", "gh01-z1-water_flow", "pump_no_flow", T0 + 1170, T0 + 1520),
            # Im lặng do deploy (lượt chạy dừng ở T0 + 3000), đã hết trước dropout nào.
            self.alert("a5", "gh01-z2-light", "device_silent", T0 + 2998, T0 + 3025),
            self.alert("a6", "gh01-z1-temperature", "threshold", T0 + 100),
            self.alert("a7", "gh01-z1-co2", "stuck_sensor", T0 + 200, T0 + 300),       # không có nhãn
            self.alert("a8", "gh01-z1-light", "out_of_range", T0 + 5000)]              # ngoài phạm vi
        restarts = ev.restart_windows(BOOTS, 60)
        out = ev.match_alerts(alerts, self.labels, self.scope, restarts, T0 + 7200)
        rules = out["per_rule"]
        self.assertEqual({k: (v["flags"], v["matched"], v["positives"], v["detected"]) for k, v in rules.items()},
                         {"out_of_range": (1, 1, 1, 1), "stuck_sensor": (1, 0, 0, 0), "device_silent": (3, 2, 2, 1),
                          "pump_no_flow": (1, 1, 1, 1), "leak": (0, 0, 0, 0)})
        self.assertEqual(rules["device_silent"]["explained_restart"], 1)
        self.assertEqual((out["threshold_alerts"], out["out_of_scope"]), (1, 1))
        self.assertEqual([u["device_id"] for u in out["missed"]], ["gh01-z1-temperature"])
        self.assertEqual([(a["alert_id"], a["explained"]) for a in out["unmatched"]],
                         [("a5", "simulator_restart"), ("a7", None)])

    def test_silence_that_ended_before_the_fault_does_not_match(self):
        alerts = [self.alert("b1", "gh01-z1-temperature", "device_silent", T0 + 500, T0 + 590)]
        out = ev.match_alerts(alerts, self.labels, self.scope, [], T0 + 7200)
        self.assertEqual(out["per_rule"]["device_silent"]["matched"], 0)
        # Cảnh báo chưa đóng (resolved_at null) kéo tới hết dữ liệu.
        alerts = [self.alert("b2", "gh01-z1-temperature", "device_silent", T0 + 595)]
        out = ev.match_alerts(alerts, self.labels, self.scope, [], T0 + 7200)
        self.assertEqual(out["per_rule"]["device_silent"]["matched"], 1)


class B2HelpersTest(unittest.TestCase):
    def test_columns_follow_catalog(self):
        cols = hourly_columns(CATALOG)
        self.assertEqual(cols[:len(HOURLY_KEY_COLUMNS)], list(HOURLY_KEY_COLUMNS))
        self.assertEqual(cols[-2:], ["computed_at", "day"])
        self.assertEqual(len(cols), len(HOURLY_KEY_COLUMNS) + 2 + len(CATALOG["sensors"]) * len(HOURLY_STATS))
        self.assertIn("water_level_coverage", cols)
        self.assertEqual(len(kmeans_columns(CATALOG)), 3 * len(CATALOG["sensors"]))
        self.assertEqual(len(sensor_pairs(CATALOG)), 45)

    def test_window_and_params(self):
        self.assertEqual(window_days(date(2026, 12, 6), 3), [date(2026, 12, 4), date(2026, 12, 5), date(2026, 12, 6)])
        params = {p["sensor_type"]: p for p in sensor_params(CATALOG, 0.001)}
        self.assertAlmostEqual(params["water_flow"]["floor"], 0.03)
        self.assertEqual(params["soil_ph"]["max_gap_ms"], 180_000)
        with self.assertRaises(ValueError):
            B2Config.from_env({"B2_K_MIN": "6", "B2_K_MAX": "4"})
        self.assertEqual(B2Config.from_env({}).window_days, 7)

    def test_evaluation_rows(self):
        points = {"zscore_local": {"spike": {"positives": 10, "detected": 9, "flags": 12, "flags_matched": 9},
                                   "any_label": {"flags": 12, "flags_matched": 11}}}
        hours = {"tp": 1, "fp": 2, "fn": 3, "tn": 10, "per_fault": {"stuck": {"positives": 2, "detected": 1}}}
        realtime = {"per_rule": {"leak": {"flags": 2, "matched": 1, "positives": 1, "detected": 1}}}
        rows = {(r["method"], r["target"]): r for r in evaluation_rows(points, hours, realtime, ev.tolerance_table())}
        spike = rows[("zscore_local", "spike")]
        self.assertEqual((spike["precision"], spike["recall"], spike["false_positives"]), (0.75, 0.9, 3))
        self.assertIsNone(rows[("zscore_local", "any_label")]["recall"])
        km = rows[("kmeans", "episode")]
        self.assertEqual((km["positives"], km["flags"], km["negatives"]), (4, 3, 12))
        self.assertAlmostEqual(km["fpr"], 2 / 12)
        self.assertEqual((rows[("kmeans", "stuck")]["recall"], rows[("kmeans", "stuck")]["precision"]), (0.5, None))
        self.assertEqual((rows[("realtime", "leak")]["precision"], rows[("realtime", "all")]["recall"]), (0.5, 1.0))
        self.assertIn("late_s", json.loads(rows[("realtime", "leak")]["tolerance"]))


class BackfillB2Test(unittest.TestCase):
    def test_one_process_per_day_then_summary(self):
        import subprocess
        from unittest import mock

        from batch.correlation_anomaly import run_backfill

        # Log py4j cũng ra stdout và bắt đầu bằng một ngày: chỉ dòng B2_DAY là ngày của lượt.
        listing = subprocess.CompletedProcess([], 0, stdout="B2_DAY 2026-11-17\nB2_DAY 2026-11-18\n"
                                              "2026-12-06 15:00:18,410 INFO py4j.clientserver: Closing down\n")
        with mock.patch("subprocess.run", return_value=listing) as run, \
                mock.patch("subprocess.call", return_value=0) as call:
            self.assertEqual(run_backfill("bf-14d"), 0)
        self.assertIn("--list-days", run.call_args.args[0])
        commands = [c.args[0][-4:] for c in call.call_args_list]
        self.assertEqual(commands[:2], [["--backfill", "bf-14d", "--date", "2026-11-17"],
                                        ["--backfill", "bf-14d", "--date", "2026-11-18"]])
        last = call.call_args_list[-1].args[0]
        self.assertEqual(last[last.index("--summary-only"):],
                         ["--summary-only", "--date", "2026-11-17", "--date", "2026-11-18"])
        with mock.patch("subprocess.run", return_value=listing), mock.patch("subprocess.call", return_value=137) as call:
            self.assertEqual(run_backfill("bf-14d"), 137)            # ngày lỗi thì dừng, không ghi báo cáo gộp
        self.assertEqual(len(call.call_args_list), 1)


class SchedulerB2Test(unittest.TestCase):
    def test_b2_runs_yesterday_once_after_its_time(self):
        plan = Plan(900, dtime(0, 10), dtime(1, 0))
        plan.finalized.add(date(2026, 12, 6))           # B1 đã chốt hôm qua (DAG B0 → B1 → B2, ADR-0013)
        self.assertIsNone(plan.b2_due(datetime(2026, 12, 7, 0, 50, tzinfo=TZ)))
        now = datetime(2026, 12, 7, 1, 5, tzinfo=TZ)
        self.assertEqual(plan.b2_due(now), date(2026, 12, 6))
        plan.b2_record(date(2026, 12, 6), now, ok=False)
        self.assertIsNone(plan.b2_due(datetime(2026, 12, 7, 1, 10, tzinfo=TZ)))  # chờ interval rồi thử lại
        retry = datetime(2026, 12, 7, 1, 21, tzinfo=TZ)
        self.assertEqual(plan.b2_due(retry), date(2026, 12, 6))
        plan.b2_record(date(2026, 12, 6), retry, ok=True)
        self.assertIsNone(plan.b2_due(datetime(2026, 12, 7, 23, 0, tzinfo=TZ)))
        self.assertIsNone(plan.b2_due(datetime(2026, 12, 8, 1, 0, tzinfo=TZ)))   # 07/12 chưa được B1 chốt
        plan.finalized.add(date(2026, 12, 7))
        self.assertEqual(plan.b2_due(datetime(2026, 12, 8, 1, 0, tzinfo=TZ)), date(2026, 12, 7))
        self.assertIsNone(Plan(900, dtime(0, 10)).b2_due(now))  # B2_RUN_AFTER=off

    def test_b2_command(self):
        cmd = b2_command(date(2026, 12, 6), {"SPARK_SUBMIT": "spark-submit"})
        self.assertEqual(cmd[0], "spark-submit")
        self.assertEqual(cmd[-3:], ["/opt/app/batch/correlation_anomaly.py", "--date", "2026-12-06"])


if __name__ == "__main__":
    unittest.main()
