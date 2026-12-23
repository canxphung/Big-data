"""Lịch tưới theo zone và lịch sử tưới theo lần bơm thật (GET /control/history).

Chạy offline: Redis, Kafka và Cassandra đều là bản giả trong bộ nhớ.
"""
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.irrigation_history import IrrigationHistoryReader, summarize_run  # noqa: E402
from src.adapters.bigdata.pump_audit import PumpAuditStore  # noqa: E402
from src.adapters.bigdata.pump_commands import MAX_DURATION_S, PumpCommandConflict  # noqa: E402
from src.core.control.scheduling.scheduler import IrrigationScheduler  # noqa: E402
from src.core.ports import DependencyUnavailable  # noqa: E402

from test_core_ports import FakeConfig, FakeRedis, MemoryDocumentStore  # noqa: E402

VN = timezone(timedelta(hours=7))
SUNDAY_0630 = datetime(2026, 12, 20, 6, 30, 10, tzinfo=VN)


def schedule(name, gh="gh01", zone="z1", start="06:30", duration=300, **extra):
    row = {"name": name, "days": ["sunday"], "start_time": start, "duration": duration}
    if gh is not None:
        row["greenhouse_id"] = gh
    if zone is not None:
        row["zone_id"] = zone
    row.update(extra)
    return row


class SchedulerZoneTest(unittest.TestCase):
    def setUp(self):
        IrrigationScheduler._instance = None
        self.store = MemoryDocumentStore()
        self.commands = MagicMock()
        self.commands.send.side_effect = lambda gh, zone, *a, **k: {"command_id": f"cmd-{gh}-{zone}", "status": "pending"}
        self.scheduler = IrrigationScheduler(
            document_store=self.store, redis_client=FakeRedis(), pump_controller=MagicMock(), config=FakeConfig(),
            command_service_provider=lambda: self.commands,
        )

    def tearDown(self):
        IrrigationScheduler._instance = None

    def sent_zones(self):
        return [call.args[:2] for call in self.commands.send.call_args_list]

    def test_new_schedule_needs_an_existing_zone(self):
        self.assertFalse(self.scheduler.add_schedule(schedule("no zone", gh=None, zone=None))["success"])
        self.assertIn("gh04", self.scheduler.add_schedule(schedule("bad gh", gh="gh04"))["message"])
        self.assertIn("z5", self.scheduler.add_schedule(schedule("bad zone", zone="z5"))["message"])
        self.assertFalse(self.scheduler.add_schedule(schedule("too long", duration=MAX_DURATION_S + 1))["success"])
        created = self.scheduler.add_schedule(schedule("ok", gh="gh03", zone="z4"))
        self.assertTrue(created["success"])
        self.assertEqual(self.store.data["schedules"][created["schedule"]["id"]]["zone_id"], "z4")

    def test_update_changes_zone_only_with_both_fields(self):
        schedule_id = self.scheduler.add_schedule(schedule("s"))["schedule"]["id"]
        self.assertFalse(self.scheduler.update_schedule(schedule_id, {"zone_id": "z2"})["success"])
        self.assertTrue(self.scheduler.update_schedule(schedule_id, {"greenhouse_id": "gh02", "zone_id": "z2"})["success"])
        self.assertEqual(self.scheduler.get_schedules()[0]["greenhouse_id"], "gh02")

    def test_each_schedule_waters_its_own_zone_at_the_same_minute(self):
        for name, gh, zone in (("a", "gh01", "z1"), ("b", "gh02", "z3"), ("c", "gh03", "z4")):
            self.scheduler.add_schedule(schedule(name, gh, zone))
        result = self.scheduler.check_schedules(SUNDAY_0630)
        self.assertEqual(self.sent_zones(), [("gh01", "z1"), ("gh02", "z3"), ("gh03", "z4")])
        self.assertTrue(all(action["success"] for action in result["actions_taken"]))
        kwargs = self.commands.send.call_args.kwargs
        self.assertEqual((kwargs["actor"], kwargs["audit_source"]), ("schedule", "schedule"))

    def test_one_schedule_per_zone_per_minute(self):
        self.scheduler.add_schedule(schedule("first", "gh02", "z1"))
        self.scheduler.add_schedule(schedule("second", "gh02", "z1"))
        result = self.scheduler.check_schedules(SUNDAY_0630)
        self.assertEqual(self.sent_zones(), [("gh02", "z1")])
        self.assertEqual(result["actions_taken"][1]["skipped"], "zone_already_scheduled")

    def test_schedule_time_is_greenhouse_local_not_container_utc(self):
        self.scheduler.add_schedule(schedule("morning"))
        self.scheduler.check_schedules(SUNDAY_0630.astimezone(timezone.utc))  # 23:30 thứ Bảy UTC
        self.assertEqual(self.sent_zones(), [("gh01", "z1")])
        IrrigationScheduler._instance = None
        utc_scheduler = IrrigationScheduler(
            document_store=MemoryDocumentStore(), redis_client=FakeRedis(), pump_controller=MagicMock(),
            config=FakeConfig(), command_service_provider=lambda: self.commands,
        )
        utc_scheduler.add_schedule(schedule("utc", start="23:30", days=["saturday"]))  # đúng giờ UTC lúc đó
        self.assertEqual(utc_scheduler.check_schedules(SUNDAY_0630.astimezone(timezone.utc))["matched_schedules"], [])

    def test_legacy_schedule_without_zone_keeps_watering_the_primary_zone(self):
        self.store.set("schedules", {"old": schedule("old", gh=None, zone=None, duration=7200)})
        IrrigationScheduler._instance = None
        legacy = IrrigationScheduler(
            document_store=self.store, redis_client=FakeRedis(), pump_controller=MagicMock(), config=FakeConfig(),
            command_service_provider=lambda: self.commands,
        )
        self.assertEqual(legacy.get_schedules()[0]["zone_id"], "z1")
        self.assertNotIn("zone_id", self.store.data["schedules"]["old"])  # không ghi đè dữ liệu cũ
        legacy.check_schedules(SUNDAY_0630)
        self.assertEqual(self.commands.send.call_args.args, ("gh01", "z1", "on", MAX_DURATION_S))

    def test_rejected_command_releases_the_claim_for_a_retry(self):
        self.scheduler.add_schedule(schedule("held", "gh01", "z2"))
        self.commands.send.side_effect = PumpCommandConflict("Zone gh01/z2 đang do 'user' điều khiển", holder="user")
        first = self.scheduler.check_schedules(SUNDAY_0630)["actions_taken"][0]
        self.assertEqual((first["success"], first["skipped"]), (False, "control_held"))
        self.commands.send.side_effect = DependencyUnavailable("Kafka down")
        second = self.scheduler.check_schedules(SUNDAY_0630)["actions_taken"][0]
        self.assertIn("Kafka down", second["message"])
        self.commands.send.side_effect = None
        self.commands.send.return_value = {"command_id": "cmd-ok"}
        third = self.scheduler.check_schedules(SUNDAY_0630)["actions_taken"][0]
        self.assertEqual((third["success"], third["command_id"]), (True, "cmd-ok"))
        self.assertEqual(self.commands.send.call_count, 3)


class RunRedis:
    """Hash + sorted set + pipeline: đủ cho PumpAuditStore.recent_runs."""

    def __init__(self):
        self.hashes, self.index = {}, {}

    def add_run(self, run_id, start_ms, **fields):
        self.hashes[f"audit:run:{run_id}"] = {"run_id": run_id, **{k: str(v) for k, v in fields.items()}}
        self.index[run_id] = start_ms

    def zrevrangebyscore(self, key, max_score, min_score, start=0, num=None, withscores=False):
        rows = sorted(((m, s) for m, s in self.index.items() if min_score <= s <= max_score), key=lambda r: -r[1])
        return [m for m, _ in rows[start:start + num]]

    def pipeline(self, transaction=False):
        redis, keys = self, []

        class Pipe:
            def hgetall(self, key):
                keys.append(key)

            def execute(self):
                return [dict(redis.hashes.get(key, {})) for key in keys]

        return Pipe()


NOW = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)


def iso(moment):
    return moment.isoformat().replace("+00:00", "Z")


def flow(moment, value, **extra):
    return {"event_time": iso(moment), "value": value, "quality": "valid", "status": "normal", "source": "simulator",
            "unit": "L/min", **extra}


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.redis = RunRedis()
        start = NOW - timedelta(hours=2)
        self.redis.add_run("done", int(start.timestamp() * 1000), greenhouse_id="gh02", zone_id="z3",
                           status="completed", started_at=iso(start), stopped_at=iso(start + timedelta(minutes=5)),
                           actual_duration_s=300, start_source="schedule", requested_duration_s=300)
        running = NOW - timedelta(minutes=2)
        self.redis.add_run("now", int(running.timestamp() * 1000), greenhouse_id="gh02", zone_id="z3",
                           status="running", started_at=iso(running), start_source="web")
        other = NOW - timedelta(hours=1)
        self.redis.add_run("other", int(other.timestamp() * 1000), greenhouse_id="gh01", zone_id="z1",
                           status="completed", started_at=iso(other), stopped_at=iso(other + timedelta(minutes=1)),
                           actual_duration_s=60, start_source="local")
        old = NOW - timedelta(days=10)
        self.redis.add_run("old", int(old.timestamp() * 1000), greenhouse_id="gh02", zone_id="z3", status="completed",
                           started_at=iso(old), stopped_at=iso(old + timedelta(minutes=1)), actual_duration_s=60)
        self.audit = PumpAuditStore(self.redis, register_scripts=False)

    def test_recent_runs_filters_zone_and_window_newest_first(self):
        runs, truncated = self.audit.recent_runs(since=NOW - timedelta(days=7), until=NOW, gh="gh02", zone="z3")
        self.assertEqual([run["run_id"] for run in runs], ["now", "done"])
        self.assertFalse(truncated)
        one, _ = self.audit.recent_runs(since=NOW - timedelta(days=7), until=NOW, limit=1)
        self.assertEqual([run["run_id"] for run in one], ["now"])
        _, cut = self.audit.recent_runs(since=NOW - timedelta(days=30), until=NOW, gh="gh09", max_scan=2, batch_size=1)
        self.assertTrue(cut)

    def test_water_is_measured_by_the_flow_sensor_not_estimated(self):
        start = NOW - timedelta(hours=2)
        run = {"run_id": "r", "greenhouse_id": "gh02", "zone_id": "z3", "status": "completed",
               "started_at": iso(start), "stopped_at": iso(start + timedelta(minutes=5)), "actual_duration_s": 300}
        points = [flow(start + timedelta(seconds=s), 8.0) for s in range(0, 300, 2)]
        event = summarize_run(run, points, NOW)
        self.assertAlmostEqual(event["water_liters"], 40.0, places=1)  # 8 L/phút × 5 phút
        self.assertTrue(event["water_complete"])
        half = summarize_run(run, points[:75], NOW)
        self.assertAlmostEqual(half["water_liters"], 20.0, places=1)
        self.assertFalse(half["water_complete"])
        self.assertIsNone(summarize_run(run, [], NOW)["water_liters"])
        self.assertIsNone(summarize_run({**run, "start_uncertain": True}, points, NOW)["duration_s"])

    def test_reader_returns_events_with_water_and_tolerates_missing_readings(self):
        start = NOW - timedelta(hours=2)
        readings = MagicMock()

        def query(gh, zone, sensor, q_start, q_end, limit, cursor):
            points = [flow(start + timedelta(seconds=s), 8.0) for s in range(0, 300, 2)] if q_end < NOW else \
                [flow(NOW - timedelta(minutes=2) + timedelta(seconds=s), 6.0) for s in range(0, 120, 2)]
            return SimpleNamespace(points=points, next_cursor=None)

        readings.query_readings.side_effect = query
        history = IrrigationHistoryReader(self.audit, lambda: readings, clock=lambda: NOW).read(gh="gh02", zone="z3")
        events = {event["run_id"]: event for event in history["irrigation_events"]}
        self.assertEqual(events["done"]["source"], "schedule")
        self.assertAlmostEqual(events["done"]["water_liters"], 40.0, places=1)
        self.assertEqual(events["now"]["duration_s"], 120)
        self.assertAlmostEqual(events["now"]["water_liters"], 12.0, places=1)
        self.assertEqual(history["statistics"]["run_count"], 2)
        self.assertIsNone(history["data_quality"]["readings_error"])

        def unavailable():
            raise DependencyUnavailable("Cassandra down")

        degraded = IrrigationHistoryReader(self.audit, unavailable, clock=lambda: NOW).read(gh="gh02", zone="z3")
        self.assertEqual(len(degraded["irrigation_events"]), 2)
        self.assertTrue(all(e["water_liters"] is None for e in degraded["irrigation_events"]))
        self.assertIn("Cassandra down", degraded["data_quality"]["readings_error"])


class HistoryRouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            raise unittest.SkipTest("fastapi chưa cài")
        from src.api.routes import control_routes
        cls.routes = control_routes
        app = FastAPI()
        app.include_router(control_routes.router, prefix="/api/control")
        cls.client = TestClient(app)

    def test_history_validates_filters_and_passes_them_through(self):
        reader = MagicMock()
        reader.read.return_value = {"irrigation_events": [], "statistics": {}, "data_quality": {}}
        with patch.object(self.routes, "_history_reader", return_value=reader), \
                patch.object(self.routes, "IrrigationDecisionMaker") as decisions:
            decisions.return_value.get_decision_history.return_value = []
            self.assertEqual(self.client.get("/api/control/history?zone=z1").status_code, 400)
            self.assertEqual(self.client.get("/api/control/history?gh=gh1").status_code, 422)
            response = self.client.get("/api/control/history?gh=gh02&zone=z3&days=3&limit=1")
        self.assertEqual(response.status_code, 200)
        reader.read.assert_called_once_with(days=3, gh="gh02", zone="z3", limit=1)
        self.assertEqual(response.json()["auto_decisions"], [])

    def test_history_reports_503_when_the_audit_log_is_down(self):
        reader = MagicMock()
        reader.read.side_effect = DependencyUnavailable("redis down")
        with patch.object(self.routes, "_history_reader", return_value=reader):
            self.assertEqual(self.client.get("/api/control/history").status_code, 503)

    def test_create_schedule_requires_zone(self):
        body = {"name": "x", "days": ["monday"], "start_time": "06:00", "duration": 60}
        self.assertEqual(self.client.post("/api/control/schedules", json=body).status_code, 422)
        self.assertEqual(self.client.post("/api/control/schedules", json={**body, "greenhouse_id": "gh01",
                                                                          "zone_id": "z1", "duration": 7200}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
