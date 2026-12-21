"""Kiểm thử thuần, adapter và API cho trung tâm phân tích hiệu quả tưới."""
import os
import pathlib
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from src.adapters.bigdata.irrigation_analytics import IrrigationAnalyticsAdapter  # noqa: E402
from src.adapters.bigdata.pump_audit import AUDIT_RUN_IDX, PumpAuditStore  # noqa: E402
from src.core.irrigation_analytics import (  # noqa: E402
    MIN_RANKING_RUNS,
    analyse_run,
    build_weekly_report,
    integrate_flow,
    observed_litres,
)
from src.core.ports import ReadingsPage, SensorPoint  # noqa: E402
from test_audit_log import FakeRedis, make_hs256_jwt  # noqa: E402

WEEK = date(2026, 12, 14)
NOW = datetime(2026, 12, 21, 17, 0, tzinfo=timezone.utc)
TZ = "Asia/Ho_Chi_Minh"


def run(run_id, start, duration=120, gh="gh01", zone="z1", **extra):
    stop = start + timedelta(seconds=duration)
    row = {
        "run_id": run_id,
        "greenhouse_id": gh,
        "zone_id": zone,
        "status": "completed",
        "start_uncertain": False,
        "started_at": start.isoformat().replace("+00:00", "Z"),
        "stopped_at": stop.isoformat().replace("+00:00", "Z"),
        "actual_duration_s": duration,
        "start_source": "web",
        "start_user_id": "must-not-leak",
        "stop_reason": "early_stop",
    }
    row.update(extra)
    return row


def measurement_points(runs, flow=8.0, moisture=None, flow_coverage=1.0, soil_coverage=1.0):
    output = {}
    by_zone = {}
    for item in runs:
        by_zone.setdefault((item["greenhouse_id"], item["zone_id"]), []).append(item)
    for (gh, zone), zone_runs in by_zone.items():
        flows = []
        soil = []
        for item in zone_runs:
            start = datetime.fromisoformat(item["started_at"].replace("Z", "+00:00"))
            stop = datetime.fromisoformat(item["stopped_at"].replace("Z", "+00:00"))
            flow_samples = max(1, round(60 * flow_coverage))
            for index in range(flow_samples):
                flows.append(SensorPoint(gh, zone, "water_flow", flow, "L/min", start + timedelta(seconds=index * 2), "normal", "valid", "device", f"{item['run_id']}-f-{index}"))
            before, after = (moisture or {}).get(item["run_id"], (24.0, 28.0))
            soil_samples = max(1, round(30 * soil_coverage))
            for index in range(soil_samples):
                soil.append(SensorPoint(gh, zone, "soil_moisture", before, "%", start - timedelta(seconds=300) + timedelta(seconds=index * 10), "normal", "valid", "device", f"{item['run_id']}-b-{index}"))
                soil.append(SensorPoint(gh, zone, "soil_moisture", after, "%", stop + timedelta(seconds=300 + index * 10), "normal", "valid", "device", f"{item['run_id']}-a-{index}"))
        output[(gh, zone, "water_flow")] = flows
        output[(gh, zone, "soil_moisture")] = soil
    return output


def acceptance_data():
    starts = [datetime(2026, 12, 14, hour, 0, tzinfo=timezone.utc) for hour in (1, 3, 5)]
    runs = [run(name, start) for name, start in zip(("A", "B", "C"), starts)]
    readings = measurement_points(runs, moisture={"A": (24, 28), "B": (30, 30), "C": (32, 34)})
    stats = [{"greenhouse_id": "gh01", "zone_id": "z1", "day": "2026-12-14", "avg": 50 * 60 / (195 * 2), "count": 195, "expected_count": 195}]
    return runs, readings, stats


class IrrigationAnalyticsCoreTest(unittest.TestCase):
    def test_acceptance_three_runs_and_leak(self):
        runs, readings, stats = acceptance_data()
        report, details = build_weekly_report(runs, readings, stats, WEEK, NOW, gh="gh01", zone="z1")
        summary = report["summary"]
        self.assertEqual(summary["run_count"], 3)
        self.assertEqual(summary["total_duration_s"], 360)
        self.assertAlmostEqual(summary["pump_water_litres"], 48)
        self.assertAlmostEqual(summary["sensor_water_litres"], 50)
        self.assertEqual(summary["sufficient_runs"], 3)
        self.assertEqual(summary["inspection_count"], 1)
        self.assertAlmostEqual(summary["efficiency_pp_per_litre"], 0.125)
        by_id = {row["run_id"]: row for row in details}
        self.assertAlmostEqual(by_id["A"]["moisture_delta_pp"], 4)
        self.assertAlmostEqual(by_id["A"]["water_litres"], 16)
        self.assertEqual(by_id["B"]["inspection"], "ineffective_watering")
        self.assertAlmostEqual(by_id["C"]["moisture_delta_pp"], 2)
        self.assertEqual(report["ranking"][0]["rank"], 1)
        self.assertEqual(report["ranking"][0]["eligible_runs"], 3)
        self.assertNotIn("start_user_id", details[0])

    def test_duplicate_run_id_and_early_stop_count_once(self):
        runs, readings, stats = acceptance_data()
        duplicate = dict(runs[0], status="running", stopped_at=None, actual_duration_s=None)
        report, _ = build_weekly_report([duplicate] + runs + [runs[0]], readings, stats, WEEK, NOW, gh="gh01")
        self.assertEqual(report["summary"]["run_count"], 3)
        self.assertEqual(report["summary"]["total_duration_s"], 360)
        self.assertEqual({row["stop_reason"] for row in report["runs"]}, {"early_stop"})

    def test_cross_week_run_splits_water_duration_but_counts_on_start_week(self):
        local_start = datetime(2026, 12, 13, 16, 59, tzinfo=timezone.utc)
        cross = run("cross", local_start)
        readings = measurement_points([cross], moisture={"cross": (20, 22)})
        current, _ = build_weekly_report([cross], readings, [], WEEK, NOW, gh="gh01", zone="z1")
        previous, _ = build_weekly_report([cross], readings, [], WEEK - timedelta(days=7), NOW, gh="gh01", zone="z1")
        self.assertEqual(current["summary"]["run_count"], 0)
        self.assertEqual(current["summary"]["total_duration_s"], 60)
        self.assertAlmostEqual(current["summary"]["pump_water_litres"], 8)
        self.assertEqual(previous["summary"]["run_count"], 1)
        self.assertEqual(previous["summary"]["total_duration_s"], 60)
        self.assertAlmostEqual(previous["summary"]["pump_water_litres"], 8)
        self.assertEqual(current["days"][0]["run_count"], 0)
        self.assertEqual(current["days"][0]["total_duration_s"], 60)
        self.assertEqual(current["days"][6]["total_duration_s"], 0)

    def test_missing_samples_and_pending_post_window_are_excluded(self):
        missing = run("missing", datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc))
        readings = measurement_points([missing], flow_coverage=0.7)
        analysed = analyse_run(missing, [missing], readings, NOW)
        self.assertFalse(analysed["sufficient_data"])
        self.assertIn("flow_coverage", analysed["exclusion_reasons"])
        self.assertIsNotNone(analysed["water_litres"])
        pending = run("pending", NOW - timedelta(minutes=7))
        pending_readings = measurement_points([pending])
        analysed = analyse_run(pending, [pending], pending_readings, NOW)
        self.assertTrue(analysed["waiting_post_moisture"])
        self.assertIn("pending_post_moisture", analysed["exclusion_reasons"])
        self.assertIsNone(analysed["inspection"])

    def test_interfering_irrigation_is_excluded(self):
        first = run("first", datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc))
        second = run("second", datetime(2026, 12, 15, 1, 7, tzinfo=timezone.utc))
        readings = measurement_points([first, second])
        analysed = analyse_run(first, [first, second], readings, NOW)
        self.assertIn("overlapping_irrigation", analysed["exclusion_reasons"])
        self.assertEqual(analysed["interfering_run_ids"], ["second"])
        self.assertFalse(analysed["sufficient_data"])

    def test_zero_flow_and_moisture_decrease(self):
        zero = run("zero", datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc))
        zero_result = analyse_run(zero, [zero], measurement_points([zero], flow=0), NOW)
        self.assertEqual(zero_result["water_litres"], 0)
        self.assertEqual(zero_result["inspection"], "pump_no_recorded_water")
        self.assertTrue(zero_result["sufficient_data"])
        decrease = run("down", datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc))
        down_result = analyse_run(decrease, [decrease], measurement_points([decrease], moisture={"down": (30, 27)}), NOW)
        self.assertEqual(down_result["moisture_delta_pp"], -3)
        self.assertEqual(down_result["inspection"], "ineffective_watering")
        self.assertTrue(down_result["sufficient_data"])

    def test_house_ranking_requires_three_eligible_runs(self):
        gh1 = [run(f"a{i}", datetime(2026, 12, 14, i * 2, 0, tzinfo=timezone.utc), gh="gh01") for i in range(3)]
        gh2 = [run(f"b{i}", datetime(2026, 12, 15, i * 2, 0, tzinfo=timezone.utc), gh="gh02") for i in range(2)]
        runs = gh1 + gh2
        readings = measurement_points(runs)
        report, _ = build_weekly_report(runs, readings, [], WEEK, NOW)
        houses = {row["greenhouse_id"]: row for row in report["ranking"]}
        self.assertEqual(houses["gh01"]["rank"], 1)
        self.assertEqual(houses["gh02"]["status"], "insufficient_data")
        self.assertIsNone(houses["gh02"]["efficiency_pp_per_litre"])
        self.assertEqual(MIN_RANKING_RUNS, 3)

    def test_invalid_duplicate_replay_and_no_tail_extension(self):
        start = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)
        stop = start + timedelta(seconds=10)
        points = [
            SensorPoint("gh01", "z1", "water_flow", 8, "L/min", start, quality="valid", source="device", message_id="1"),
            SensorPoint("gh01", "z1", "water_flow", 20, "L/min", start, quality="valid", source="device", message_id="2"),
            SensorPoint("gh01", "z1", "water_flow", 30, "L/min", start + timedelta(seconds=2), quality="valid", source="replay", message_id="3"),
            SensorPoint("gh01", "z1", "water_flow", 8, "L/min", start + timedelta(seconds=4), quality="invalid", source="device", message_id="4"),
            SensorPoint("gh01", "z1", "water_flow", 100, "L/min", start + timedelta(seconds=6), quality="valid", source="device", message_id="5"),
            SensorPoint("gh01", "z1", "water_flow", 8, "L/min", start + timedelta(seconds=8), quality="valid", source="device", message_id="6"),
        ]
        result = integrate_flow(points, start, stop)
        self.assertAlmostEqual(result["litres"], 8 * 4 / 60)
        self.assertAlmostEqual(result["coverage"], 0.4)
        self.assertIsNone(integrate_flow([], start, stop)["litres"])

    def test_daily_water_zero_or_missing_and_provisional_comparison(self):
        self.assertEqual(observed_litres({"avg": 0, "count": 10}, 2), 0)
        self.assertIsNone(observed_litres({"avg": 8, "count": 0}, 2))
        runs, readings, stats = acceptance_data()
        now = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)
        report, _ = build_weekly_report(runs, readings, stats, WEEK, now, gh="gh01", zone="z1")
        self.assertTrue(report["provisional"])
        self.assertEqual(report["comparison"]["comparison_end"], "2026-12-08T17:00:00.000Z")
        self.assertIsNone(report["comparison"]["metrics"]["sensor_water_litres"]["previous"])
        self.assertIsNone(report["comparison"]["metrics"]["sensor_water_litres"]["change_pct"])

    def test_unconfirmed_states_never_infer_duration(self):
        base = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)
        for status, extra in (("running", {}), ("unknown_duration", {"stop_reason": "boot_changed"}), ("completed", {"start_uncertain": True})):
            item = run(status, base, status=status, **extra)
            result = analyse_run(item, [item], {}, NOW)
            self.assertFalse(result["confirmed"])
            self.assertIsNone(result["actual_duration_s"])

    def test_measured_days_counts_distinct_days_and_zero_sample_rows_affect_completeness(self):
        stats = [
            {"greenhouse_id": "gh01", "zone_id": "z1", "day": "2026-12-14", "avg": 2.0, "count": 100, "expected_count": 200},
            {"greenhouse_id": "gh01", "zone_id": "z1", "day": "2026-12-15", "avg": 4.0, "count": 100, "expected_count": 200},
            {"greenhouse_id": "gh01", "zone_id": "z1", "day": "2026-12-16", "avg": None, "count": 0, "expected_count": 200},
        ]
        report, _ = build_weekly_report([], {}, stats, WEEK, NOW, gh="gh01", zone="z1")
        summary = report["summary"]
        self.assertEqual(summary["measured_days"], 2)
        self.assertAlmostEqual(summary["sensor_water_litres"], (2.0 + 4.0) * 100 * 2 / 60)
        self.assertAlmostEqual(summary["data_completeness"], 200 / 600)
        self.assertIsNone(observed_litres({"avg": 5, "count": 10}, 0))

    def test_source_errors_propagate_none_instead_of_fake_zeros(self):
        report, _ = build_weekly_report([], {}, [], WEEK, NOW, source_errors={"audit": "redis down", "daily_stats": "cassandra down"})
        for key in ("run_count", "total_duration_s", "pump_water_litres", "sensor_water_litres", "efficiency_pp_per_litre"):
            self.assertIsNone(report["summary"][key])
        self.assertIsNone(report["summary"]["measured_days"])
        self.assertIsNone(report["days"][0]["run_count"])
        self.assertIsNone(report["days"][0]["pump_water_litres"])
        self.assertIsNone(report["zones"][0]["run_count"])
        self.assertEqual(report["ranking"][0]["status"], "source_unavailable")
        self.assertIsNone(report["ranking"][0]["run_count"])
        self.assertIsNone(report["comparison"]["metrics"]["run_count"]["previous"])

        runs, _readings, stats = acceptance_data()
        no_readings, details = build_weekly_report(runs, {}, stats, WEEK, NOW, gh="gh01", zone="z1", source_errors={"readings": "cassandra raw down"})
        self.assertIsNone(no_readings["summary"]["pump_water_litres"])
        self.assertAlmostEqual(no_readings["summary"]["sensor_water_litres"], 50)
        self.assertIn("readings_unavailable", details[0]["exclusion_reasons"])
        self.assertIsNone(details[0]["flow_coverage"])

    def test_uncertain_runs_without_started_at_remain_visible_without_inferred_duration(self):
        uncertain = {
            "run_id": "boot-lost",
            "greenhouse_id": "gh01",
            "zone_id": "z1",
            "status": "unknown_duration",
            "start_uncertain": True,
            "started_at": None,
            "first_seen_at": "2026-12-14T02:00:00.000Z",
            "stopped_at": "2026-12-14T02:05:00.000Z",
            "actual_duration_s": None,
            "start_source": "unknown",
            "stop_reason": "missing_start",
        }
        report, details = build_weekly_report([uncertain], {}, [], WEEK, NOW, gh="gh01", zone="z1")
        self.assertEqual(report["summary"]["run_count"], 1)
        self.assertEqual(report["summary"]["confirmed_run_count"], 0)
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["first_seen_at"], "2026-12-14T02:00:00.000Z")
        self.assertIsNone(details[0]["actual_duration_s"])
        self.assertFalse(details[0]["confirmed"])

    def test_overlapping_active_and_gap_window_runs_and_duplicate_preference(self):
        first = run("first", datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc))
        gap_run = run("gap", datetime(2026, 12, 15, 1, 3, tzinfo=timezone.utc), duration=30)
        analysed_gap = analyse_run(first, [first, gap_run], measurement_points([first, gap_run]), NOW)
        self.assertIn("overlapping_irrigation", analysed_gap["exclusion_reasons"])
        self.assertEqual(analysed_gap["interfering_run_ids"], ["gap"])

        running = dict(run("active", datetime(2026, 12, 15, 1, 8, tzinfo=timezone.utc)), status="running", stopped_at=None, actual_duration_s=None)
        analysed_running = analyse_run(first, [first, running], measurement_points([first]), NOW)
        self.assertIn("overlapping_irrigation", analysed_running["exclusion_reasons"])
        self.assertEqual(analysed_running["interfering_run_ids"], ["active"])

        uncertain_dup = dict(first, start_uncertain=True)
        report, _ = build_weekly_report([uncertain_dup, first], measurement_points([first]), [], WEEK, NOW, gh="gh01", zone="z1")
        self.assertEqual(report["summary"]["confirmed_run_count"], 1)

    def test_raw_retention_cutoff_and_non_valid_quality_rejected(self):
        old_week = WEEK - timedelta(days=35)
        old_run = run("old", datetime(2026, 11, 10, 1, 0, tzinfo=timezone.utc))
        old_stats = [{"greenhouse_id": "gh01", "zone_id": "z1", "day": "2026-11-10", "avg": 6.0, "count": 30, "expected_count": 30}]
        report, details = build_weekly_report([old_run], measurement_points([old_run]), old_stats, old_week, NOW, gh="gh01", zone="z1")
        self.assertTrue(report["data_quality"]["raw_detail_limited"])
        self.assertIn("raw_history_expired", details[0]["exclusion_reasons"])
        self.assertFalse(details[0]["sufficient_data"])
        self.assertAlmostEqual(report["summary"]["sensor_water_litres"], 6.0)

        prev_week_old = run("prev-old", datetime(2026, 11, 21, 17, 0, tzinfo=timezone.utc))
        fresh_report, _ = build_weekly_report([prev_week_old], {}, [], WEEK, NOW, gh="gh01", zone="z1")
        self.assertFalse(fresh_report["data_quality"]["raw_detail_limited"])

        start = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)
        stop = start + timedelta(seconds=6)
        points = [
            SensorPoint("gh01", "z1", "water_flow", 8, "L/min", start, quality="valid", source="device", message_id="ok"),
            SensorPoint("gh01", "z1", "water_flow", 20, "L/min", start + timedelta(seconds=2), quality="corrupt", source="device", message_id="bad"),
        ]
        self.assertAlmostEqual(integrate_flow(points, start, stop)["litres"], 8 * 2 / 60)

    def test_ranking_two_houses_with_different_run_counts(self):
        gh1 = [run(f"g1-{i}", datetime(2026, 12, 14, i * 2, 0, tzinfo=timezone.utc), gh="gh01") for i in range(4)]
        gh2 = [run(f"g2-{i}", datetime(2026, 12, 14, i * 2 + 1, 0, tzinfo=timezone.utc), gh="gh02") for i in range(3)]
        moisture = {
            "g1-0": (20, 22), "g1-1": (20, 22), "g1-2": (20, 22), "g1-3": (20, 22),
            "g2-0": (20, 24), "g2-1": (20, 24), "g2-2": (20, 24),
        }
        readings = measurement_points(gh1 + gh2, moisture=moisture)
        # gh01 có 1 lần không đủ phủ độ ẩm -> còn 3/4 đủ điều kiện
        readings[("gh01", "z1", "soil_moisture")] = [
            p for p in readings[("gh01", "z1", "soil_moisture")] if not (p.message_id or "").startswith("g1-3-a-")
        ]
        report, _ = build_weekly_report(gh1 + gh2, readings, [], WEEK, NOW)
        by_gh = {row["greenhouse_id"]: row for row in report["ranking"]}
        self.assertEqual(by_gh["gh02"]["rank"], 1)
        self.assertEqual(by_gh["gh01"]["rank"], 2)
        self.assertEqual((by_gh["gh01"]["eligible_runs"], by_gh["gh01"]["run_count"]), (3, 4))
        self.assertEqual((by_gh["gh02"]["eligible_runs"], by_gh["gh02"]["run_count"]), (3, 3))
        self.assertGreater(by_gh["gh02"]["efficiency_pp_per_litre"], by_gh["gh01"]["efficiency_pp_per_litre"])


class FakeReadings:
    def __init__(self, points):
        self.points = points
        self.calls = []

    def query_readings(self, gh, zone, sensor_type, start, end, limit=500, cursor=None):
        self.assert_range(start, end)
        self.calls.append((gh, zone, sensor_type, start, end, limit, cursor))
        selected = [point for point in self.points.get((gh, zone, sensor_type), []) if start <= point.event_time < end]
        selected.sort(key=lambda point: point.event_time, reverse=True)
        offset = int(cursor or 0)
        page = selected[offset:offset + 2]
        next_cursor = str(offset + 2) if offset + 2 < len(selected) else None
        return ReadingsPage(page, next_cursor)

    @staticmethod
    def assert_range(start, end):
        if end - start > timedelta(days=7):
            raise ValueError("range quá dài")


class IrrigationAnalyticsAdapterTest(unittest.TestCase):
    def test_reads_real_ai4_store_by_run_index_and_cross_period(self):
        redis = FakeRedis()
        audit = PumpAuditStore(redis)
        start = datetime(2026, 12, 13, 16, 59, tzinfo=timezone.utc)
        updated = start
        audit.record_pump_state("gh01", "z1", "off", start - timedelta(seconds=1), "b1", 1, None, updated)
        audit.record_pump_state("gh01", "z1", "on", start, "b1", 2, "cmd-start", updated)
        audit.record_pump_state("gh01", "z1", "off", start + timedelta(seconds=120), "b1", 3, "cmd-start", updated)
        self.assertTrue(redis.zcard(AUDIT_RUN_IDX) > 0)
        adapter = IrrigationAnalyticsAdapter(redis, MagicMock(), MagicMock(), clock=lambda: NOW, run_batch_size=1)
        runs = adapter.read_runs(datetime(2026, 12, 13, 17, 0, tzinfo=timezone.utc), datetime(2026, 12, 13, 18, 0, tzinfo=timezone.utc))
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["actual_duration_s"], 120)
        self.assertEqual(runs[0]["start_source"], "unknown")
        self.assertNotIn("start_user_id", runs[0])

    def test_merges_windows_pages_all_and_limits_queries(self):
        runs, points, stats = acceptance_data()
        fake = FakeReadings(points)
        daily = MagicMock()
        daily.query.return_value = [{"zone_id": "z1", "day": "2026-12-14", "avg": 8, "count": 195, "expected_count": 195}]
        adapter = IrrigationAnalyticsAdapter(FakeRedis(), fake, daily, clock=lambda: NOW)
        adapter._scan_runs = MagicMock(return_value=(runs, False))
        report, details = adapter.build_report(WEEK, "gh01", "z1")
        self.assertAlmostEqual(report["summary"]["pump_water_litres"], 48)
        self.assertTrue(all(call[4] - call[3] <= timedelta(days=7) for call in fake.calls))
        self.assertTrue(any(call[6] is not None for call in fake.calls))
        soil_calls = [call for call in fake.calls if call[2] == "soil_moisture"]
        self.assertEqual(len({(call[3], call[4]) for call in soil_calls}), 6)
        self.assertEqual(len(details), 3)

    def test_redis_failure_preserves_cassandra_daily_total(self):
        redis = FakeRedis()
        redis.zrevrangebyscore = MagicMock(side_effect=RuntimeError("redis down"))
        daily = MagicMock()
        daily.query.return_value = [{"zone_id": "z1", "day": "2026-12-14", "avg": 0, "count": 2, "expected_count": 2}]
        adapter = IrrigationAnalyticsAdapter(redis, MagicMock(), daily, clock=lambda: NOW)
        report, details = adapter.build_report(WEEK, "gh01", "z1")
        self.assertIn("audit", report["data_quality"]["source_errors"])
        self.assertEqual(report["summary"]["sensor_water_litres"], 0)
        self.assertIsNone(report["summary"]["pump_water_litres"])
        self.assertEqual(details, [])

    def test_scan_runs_respects_max_scan_limit_and_reports_truncation(self):
        redis = FakeRedis()
        audit = PumpAuditStore(redis)
        for idx in range(3):
            start = datetime(2026, 12, 14, idx + 1, 0, tzinfo=timezone.utc)
            audit.record_pump_state("gh01", "z1", "off", start - timedelta(seconds=1), "b1", idx * 3 + 1, None, start)
            audit.record_pump_state("gh01", "z1", "on", start, "b1", idx * 3 + 2, f"c-{idx}", start)
            audit.record_pump_state("gh01", "z1", "off", start + timedelta(seconds=60), "b1", idx * 3 + 3, f"c-{idx}", start)
        daily = MagicMock()
        daily.query.return_value = []
        adapter = IrrigationAnalyticsAdapter(redis, FakeReadings({}), daily, clock=lambda: NOW, run_batch_size=1, max_scan_runs=2)
        report, _details = adapter.build_report(WEEK, "gh01", "z1")
        self.assertTrue(report["data_quality"]["audit_truncated"])
        self.assertEqual(report["summary"]["run_count"], 2)


class IrrigationAnalyticsRoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            raise unittest.SkipTest("fastapi chưa cài")
        from src.api.routes import irrigation_analytics_routes
        cls.routes = irrigation_analytics_routes
        cls._env = {key: os.environ.get(key) for key in ("JWT_SECRET", "CORE_WRITE_ROLES")}
        os.environ["JWT_SECRET"] = "irrigation-analytics-test-secret"
        os.environ["CORE_WRITE_ROLES"] = "admin,manager"
        runs, readings, stats = acceptance_data()
        cls.report, cls.details = build_weekly_report(runs, readings, stats, WEEK, NOW, gh="gh01", zone="z1")
        cls.adapter = MagicMock()
        cls.adapter.build_report.return_value = (cls.report, cls.details)
        cls.patcher = patch.object(irrigation_analytics_routes, "_adapter", return_value=cls.adapter)
        cls.patcher.start()
        app = FastAPI()
        app.include_router(irrigation_analytics_routes.router, prefix="/api/irrigation-analytics")
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.patcher.stop()
        for key, value in cls._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def auth(self, role="manager"):
        return {"Authorization": f"Bearer {make_hs256_jwt('manager-1', role, 'irrigation-analytics-test-secret')}"}

    def test_auth_weekly_and_no_account_fields(self):
        path = "/api/irrigation-analytics/weekly"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.auth("user")).status_code, 403)
        response = self.client.get(path, params={"week_start": WEEK.isoformat(), "gh": "gh01", "zone": "z1"}, headers=self.auth())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["summary"]["run_count"], 3)
        self.assertNotIn("start_user_id", response.text)
        self.assertNotIn("must-not-leak", response.text)
        self.assertEqual(self.client.get(path, params={"week_start": "2026-12-15"}, headers=self.auth()).status_code, 400)
        self.assertEqual(self.client.get(path, params={"week_start": "2099-01-05"}, headers=self.auth()).status_code, 400)
        self.assertEqual(self.client.get(path, params={"gh": "bad"}, headers=self.auth()).status_code, 400)
        self.assertEqual(self.client.get(path, params={"zone": "z1"}, headers=self.auth()).status_code, 400)
        spoofed = {"X-Auth-User-ID": "u1", "X-Auth-User-Role": "admin"}
        self.assertEqual(self.client.get(path, headers=spoofed).status_code, 401)

    def test_run_pagination_is_stable_and_has_raw_points_only_in_page(self):
        first = self.client.get("/api/irrigation-analytics/runs", params={"week_start": WEEK, "gh": "gh01", "zone": "z1", "limit": 2}, headers=self.auth()).json()
        self.assertEqual(first["total"], 3)
        self.assertIn("data_quality", first)
        self.assertEqual(len(first["items"]), 2)
        self.assertTrue(first["items"][0]["moisture_points"])
        second = self.client.get("/api/irrigation-analytics/runs", params={"week_start": WEEK, "gh": "gh01", "zone": "z1", "limit": 2, "cursor": first["next_cursor"]}, headers=self.auth()).json()
        self.assertIsNone(second["next_cursor"])
        ids = [row["run_id"] for row in first["items"] + second["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(ids), {"A", "B", "C"})
        wrong_filter = self.client.get("/api/irrigation-analytics/runs", params={"week_start": WEEK, "gh": "gh01", "zone": "z1", "limit": 2, "cursor": first["next_cursor"] + "bad"}, headers=self.auth())
        self.assertEqual(wrong_filter.status_code, 400)


if __name__ == "__main__":
    unittest.main()
