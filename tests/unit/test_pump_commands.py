"""Lệnh bơm qua pipeline (ADR-0002, ADR-0003): kiểm tra đầu vào, adapter, bộ điều khiển, API /api/bigdata.

Không cần Kafka hay Redis. Phần chạy Lua (quyền điều khiển, idempotency, hoàn tác khi Kafka lỗi, phản hồi)
kiểm trên Redis thật ở tests/integration/test_actuator_feedback_live.py.
"""
import json
import os
import pathlib
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock
from unittest.mock import MagicMock

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.actuator_feedback import ActuatorFeedback  # noqa: E402
from src.adapters.bigdata.pump_commands import (PumpCommandConflict, PumpCommandError,  # noqa: E402
                                                PumpCommandService)
from src.adapters.cloud.actuators.water_pump import actor_for  # noqa: E402
from src.adapters.bigdata.device_adapter import BigDataDeviceAdapter  # noqa: E402
from src.core.ports import DependencyUnavailable  # noqa: E402

NOW = datetime(2026, 12, 5, 8, 0, 0, tzinfo=timezone.utc)


class HashRedis:
    """Chỉ đủ cho đường đọc (hgetall); gọi Lua là lỗi của test."""

    def __init__(self):
        self.hashes = {}

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def register_script(self, _source):
        def run(**_kwargs):
            raise AssertionError("Lua không được chạy trong unit test này")
        return run


class ValidationTest(unittest.TestCase):
    def test_invalid_commands_are_rejected_before_redis_is_touched(self):
        svc = PumpCommandService(HashRedis(), MagicMock(), clock=lambda: NOW)
        for args, kwargs in ((("gh1", "z1", "on", 60), {}), (("gh01", "z1/#", "on", 60), {}),
                             (("gh01", "z1", "toggle", 60), {}), (("gh01", "z1", "on", 0), {}),
                             (("gh01", "z1", "on", 3601), {}), (("gh01", "z1", "on", None), {}),
                             (("gh01", "z1", "on", 60), {"actor": "admin"}),
                             (("gh01", "z1", "on", 60), {"idempotency_key": "has space"}),
                             (("gh01", "z1", "on", 60), {"idempotency_key": "x" * 129})):
            with self.assertRaises(PumpCommandError, msg=(args, kwargs)):
                svc.send(*args, **kwargs)

    def test_reader_maps_contract_fields_without_kafka(self):
        redis = HashRedis()
        redis.hashes["cmd:c-1"] = {"command_id": "c-1", "action": "on", "duration_s": "60", "status": "rejected",
                                   "rejection_reason": "local_controller"}
        redis.hashes["gh:gh01:z:z1:pump:control"] = {"actor": "user", "command_id": "c-1", "action": "on",
                                                     "until": "2026-12-05T08:02:00.000Z", "priority": "3"}
        reader = PumpCommandService(redis, producer=None)
        got = reader.get("c-1")
        self.assertEqual((got["status"], got["reason"], got["duration_s"]), ("rejected", "local_controller", 60))
        self.assertIsNone(reader.get("missing"))
        self.assertEqual(reader.control("gh01", "z1")["actor"], "user")
        self.assertIsNone(reader.control("gh01", "z2"))


class AdapterCommandTest(unittest.TestCase):
    def test_adapter_queues_commands_for_primary_zone(self):
        svc = MagicMock()
        svc.send.return_value = {"command_id": "c"}
        adapter = BigDataDeviceAdapter(repository=MagicMock(), command_service_provider=lambda: svc)
        self.assertTrue(adapter.turn_actuator_on())
        svc.send.assert_called_with("gh01", "z1", "on", adapter.default_duration_s, "user")
        self.assertTrue(adapter.turn_actuator_on("pump", duration_s=45, actor="schedule"))
        svc.send.assert_called_with("gh01", "z1", "on", 45, "schedule")
        self.assertTrue(adapter.turn_actuator_off(actor="auto"))
        svc.send.assert_called_with("gh01", "z1", "off", None, "auto")
        self.assertFalse(adapter.publish("water_pump", "maybe"))

    def test_adapter_reports_failure_and_reason_instead_of_faking_success(self):
        svc = MagicMock()
        svc.send.side_effect = PumpCommandConflict("Zone gh01/z1 đang do 'user' điều khiển", holder="user")
        adapter = BigDataDeviceAdapter(repository=MagicMock(), command_service_provider=lambda: svc)
        self.assertFalse(adapter.turn_actuator_on(actor="auto"))
        self.assertIn("'user'", adapter.last_error)

        def unavailable():
            raise DependencyUnavailable("no kafka")
        adapter = BigDataDeviceAdapter(repository=MagicMock(), command_service_provider=unavailable)
        self.assertFalse(adapter.turn_actuator_on())


class ControllerActorTest(unittest.TestCase):
    def test_sources_map_to_actor_priority(self):
        self.assertEqual([actor_for(s) for s in ("manual", "system", "schedule", "auto", None, "other")],
                         ["user", "user", "schedule", "auto", "user", "user"])


class FeedbackParsingTest(unittest.TestCase):
    """Nhánh từ chối của ActuatorFeedback không chạm Redis/Lua."""

    def setUp(self):
        self.feedback = ActuatorFeedback(MagicMock(), clock=lambda: NOW)

    def envelope(self, topic, payload, **over):
        doc = {"mqtt_topic": topic, "parse_error": None, "payload_encoding": "text", "payload": payload}
        doc.update(over)
        return json.dumps(doc).encode()

    def test_rejects_bad_records(self):
        topic = "greenhouse/gh01/z1/actuator/pump/result"
        cases = {
            "invalid_envelope": b"{nope",
            "invalid_payload": self.envelope(topic, "{x", parse_error="invalid_json"),
            "unknown_topic": self.envelope("greenhouse/gh01/z1/sensor/light", "{}"),
            "invalid_result": self.envelope(topic, json.dumps({"command_id": "c", "result": "done"})),
            "invalid_state": self.envelope("greenhouse/gh01/z1/actuator/pump/state",
                                           json.dumps({"state": "rejected", "event_time": "2026-12-05T08:00:00Z",
                                                       "boot_id": "b", "seq": 1, "command_id": None})),
        }
        for expected, value in cases.items():
            self.assertEqual(self.feedback.handle(value), expected)


class BigDataRoutesTest(unittest.TestCase):
    def setUp(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi chưa cài")
        from src.api.routes import bigdata_routes
        from src.infrastructure import get_service_factory

        self.factory = get_service_factory()
        self.saved = dict(self.factory.services)
        self.svc = MagicMock()
        self.svc.send.return_value = {"command_id": "c-1", "status": "pending", "issued_at": "t", "expires_at": "t2"}
        self.redis = HashRedis()
        self.factory.override('pump_command_service', self.svc)
        self.factory.override('redis_client', MagicMock(redis=self.redis))
        app = FastAPI()
        app.include_router(bigdata_routes.router, prefix="/api/bigdata")
        self.client = TestClient(app)

    def tearDown(self):
        self.factory.services.clear()
        self.factory.services.update(self.saved)

    def test_post_is_manual_command_with_idempotency_key(self):
        response = self.client.post("/api/bigdata/zones/gh01/z1/pump/on", json={"duration_s": 30},
                                    headers={"Idempotency-Key": "k-1"})
        self.assertEqual((response.status_code, response.json()["status"]), (202, "pending"))
        self.svc.send.assert_called_with("gh01", "z1", "on", 30, actor="user", idempotency_key="k-1")
        self.client.post("/api/bigdata/zones/gh01/z1/pump/off", json={"duration_s": 30})
        self.svc.send.assert_called_with("gh01", "z1", "off", None, actor="user", idempotency_key=None)

    def test_replay_is_200_and_conflicts_are_409(self):
        self.svc.send.return_value = {"command_id": "c-1", "status": "applied", "replayed": True}
        self.assertEqual(self.client.post("/api/bigdata/zones/gh01/z1/pump/on").status_code, 200)
        self.svc.send.side_effect = PumpCommandConflict("held", holder="schedule", until="2026-12-05T08:10:00Z")
        response = self.client.post("/api/bigdata/zones/gh01/z1/pump/on")
        self.assertEqual((response.status_code, response.json()["detail"]["holder"]), (409, "schedule"))

    def test_validation_and_unavailable(self):
        self.assertEqual(self.client.post("/api/bigdata/zones/gh01/z1/pump/blink").status_code, 400)
        self.assertEqual(self.client.post("/api/bigdata/zones/gh01/z1/pump/on", json={"duration_s": 0}).status_code, 422)
        self.svc.send.side_effect = PumpCommandError("bad zone")
        self.assertEqual(self.client.post("/api/bigdata/zones/x/z1/pump/on").status_code, 400)
        self.svc.send.side_effect = DependencyUnavailable("kafka down")
        self.assertEqual(self.client.post("/api/bigdata/zones/gh01/z1/pump/on").status_code, 503)

    def test_reads_command_and_zone_pump_status(self):
        self.redis.hashes["cmd:c-9"] = {"command_id": "c-9", "status": "applied", "action": "on", "duration_s": "60"}
        self.redis.hashes["gh:gh01:z:z1:actuator:pump:state"] = {"state": "on", "command_id": "c-9",
                                                                 "event_time": "2026-12-05T08:00:01.000Z"}
        self.redis.hashes["gh:gh01:z:z1:pump:control"] = {"actor": "user", "command_id": "c-9", "action": "on",
                                                          "until": "2026-12-05T08:02:00.000Z"}
        self.assertEqual(self.client.get("/api/bigdata/commands/c-9").json()["status"], "applied")
        self.assertEqual(self.client.get("/api/bigdata/commands/nope").status_code, 404)
        pump = self.client.get("/api/bigdata/zones/gh01/z1/pump").json()
        self.assertEqual((pump["state"], pump["control"]["actor"]), ("on", "user"))
        empty = self.client.get("/api/bigdata/zones/gh01/z2/pump").json()
        self.assertEqual((empty["state"], empty["control"]), (None, None))

    def test_zone_pump_mode_follows_core_zones(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("PUMP_CORE_ZONES", None)  # mặc định như simulator: chỉ gh01/z1 không tự tưới
            self.assertEqual(self.client.get("/api/bigdata/zones/gh01/z1/pump").json()["mode"], "core")
            self.assertEqual(self.client.get("/api/bigdata/zones/gh01/z3/pump").json()["mode"], "local")
            os.environ["PUMP_CORE_ZONES"] = " gh02/z3 ,gh01/z2"
            modes = {zone: self.client.get(f"/api/bigdata/zones/{zone}/pump").json()["mode"]
                     for zone in ("gh01/z1", "gh01/z2", "gh02/z3")}
            self.assertEqual(modes, {"gh01/z1": "local", "gh01/z2": "core", "gh02/z3": "core"})
            os.environ["PUMP_CORE_ZONES"] = ""  # không zone nào: mọi thiết bị tự tưới
            self.assertEqual(self.client.get("/api/bigdata/zones/gh01/z1/pump").json()["mode"], "local")

    def test_compose_gives_core_and_simulator_the_same_core_zones(self):
        compose = (pathlib.Path(__file__).resolve().parents[2] / "compose.yaml").read_text(encoding="utf-8")
        self.assertEqual(compose.count("PUMP_CORE_ZONES: ${SIM_PRIMARY_ZONES:-gh01/z1}\n"), 1)
        self.assertEqual(compose.count("SIM_PRIMARY_ZONES: ${SIM_PRIMARY_ZONES:-gh01/z1}\n"), 1)


if __name__ == '__main__':
    unittest.main()
