"""Lệnh bơm qua pipeline (ADR-0002): PumpCommandService, adapter Big Data, API /api/bigdata.

Không cần Kafka hay Redis: producer và Redis là bản giả. Lua của ActuatorFeedback kiểm ở
tests/integration/test_actuator_feedback_live.py.
"""
import json
import pathlib
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.actuator_feedback import ActuatorFeedback  # noqa: E402
from src.adapters.bigdata.pump_commands import PumpCommandError, PumpCommandService  # noqa: E402
from src.adapters.cloud.adafruit.bigdata_adapter import BigDataAdafruitAdapter  # noqa: E402
from src.core.ports import DependencyUnavailable  # noqa: E402

NOW = datetime(2026, 12, 5, 8, 0, 0, tzinfo=timezone.utc)
SCHEMA = json.loads((CORE_PATH.parents[1] / 'packages/contracts/schemas/pump_command.v1.schema.json').read_text())


class HashRedis:
    def __init__(self):
        self.hashes, self.ttl = {}, {}

    def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    def expire(self, key, seconds):
        self.ttl[key] = seconds

    def delete(self, key):
        self.hashes.pop(key, None)

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))


class FakeProducer:
    def __init__(self, error=None, deliver=True, raise_on_produce=None):
        self.records, self.error, self.deliver, self.raise_on_produce = [], error, deliver, raise_on_produce

    def produce(self, topic, key, value, on_delivery):
        if self.raise_on_produce:
            raise self.raise_on_produce
        self.records.append((topic, key, value))
        self._callback = on_delivery

    def flush(self, _timeout):
        if self.deliver:
            self._callback(self.error, None)
        return 0


def service(producer=None, redis=None):
    return PumpCommandService(redis or HashRedis(), producer or FakeProducer(), clock=lambda: NOW,
                              new_id=lambda: "cmd-1")


class PumpCommandServiceTest(unittest.TestCase):
    def test_send_writes_pending_then_queues_contract_command(self):
        redis, producer = HashRedis(), FakeProducer()
        result = service(producer, redis).send("gh01", "z1", "on", 120)
        self.assertEqual(result, {"command_id": "cmd-1", "status": "pending", "issued_at": "2026-12-05T08:00:00.000Z",
                                  "expires_at": "2026-12-05T08:01:00.000Z"})
        topic, key, value = producer.records[0]
        command = json.loads(value)
        self.assertEqual((topic, key), ("iot.actuator.commands", b"gh01-z1"))
        self.assertEqual((command["action"], command["duration_s"], command["actor"]), ("on", 120, "user"))
        try:
            import jsonschema
            jsonschema.validate(command, SCHEMA)
        except ImportError:
            pass
        stored = redis.hashes["cmd:cmd-1"]
        self.assertEqual((stored["status"], stored["rejection_reason"], redis.ttl["cmd:cmd-1"]), ("pending", "", 86400))

    def test_off_has_no_duration(self):
        producer = FakeProducer()
        service(producer).send("gh01", "z1", "off", 999)
        self.assertNotIn("duration_s", json.loads(producer.records[0][2]))

    def test_invalid_commands_are_rejected_before_anything_is_written(self):
        redis = HashRedis()
        for args in (("gh1", "z1", "on", 60), ("gh01", "z1/#", "on", 60), ("gh01", "z1", "toggle", 60),
                     ("gh01", "z1", "on", 0), ("gh01", "z1", "on", 3601), ("gh01", "z1", "on", None)):
            with self.assertRaises(PumpCommandError, msg=args):
                service(redis=redis).send(*args)
        with self.assertRaises(PumpCommandError):
            service(redis=redis).send("gh01", "z1", "on", 60, actor="admin")
        self.assertEqual(redis.hashes, {})

    def test_kafka_failure_leaves_no_pending_command(self):
        for producer in (FakeProducer(error="broker down"), FakeProducer(deliver=False),
                         FakeProducer(raise_on_produce=BufferError("queue full"))):
            redis = HashRedis()
            with self.assertRaises(DependencyUnavailable):
                service(producer, redis).send("gh01", "z1", "on", 60)
            self.assertEqual(redis.hashes, {})

    def test_get_maps_contract_fields(self):
        redis = HashRedis()
        service(redis=redis).send("gh01", "z1", "on", 60)
        redis.hashes["cmd:cmd-1"].update(status="rejected", rejection_reason="local_controller")
        got = service(redis=redis).get("cmd-1")
        self.assertEqual((got["status"], got["reason"], got["duration_s"]), ("rejected", "local_controller", 60))
        self.assertIsNone(service(redis=redis).get("missing"))


class AdapterCommandTest(unittest.TestCase):
    def test_adapter_queues_commands_for_primary_zone(self):
        svc = MagicMock()
        svc.send.return_value = {"command_id": "c"}
        adapter = BigDataAdafruitAdapter(repository=MagicMock(), command_service_provider=lambda: svc)
        self.assertTrue(adapter.turn_actuator_on())
        svc.send.assert_called_with("gh01", "z1", "on", adapter.default_duration_s, "user")
        self.assertTrue(adapter.turn_actuator_off())
        svc.send.assert_called_with("gh01", "z1", "off", None, "user")
        self.assertTrue(adapter.publish("water_pump", 1, duration_s=30))
        svc.send.assert_called_with("gh01", "z1", "on", 30, "user")
        self.assertFalse(adapter.publish("water_pump", "maybe"))

    def test_adapter_reports_failure_instead_of_faking_success(self):
        def unavailable():
            raise DependencyUnavailable("no kafka")
        adapter = BigDataAdafruitAdapter(repository=MagicMock(), command_service_provider=unavailable)
        self.assertFalse(adapter.turn_actuator_on())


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
        self.redis, self.producer = HashRedis(), FakeProducer()
        self.factory.override('pump_command_service', service(self.producer, self.redis))
        self.factory.override('redis_client', MagicMock(redis=self.redis))
        app = FastAPI()
        app.include_router(bigdata_routes.router, prefix="/api/bigdata")
        self.client = TestClient(app)

    def tearDown(self):
        self.factory.services.clear()
        self.factory.services.update(self.saved)

    def test_post_returns_202_and_status_is_readable(self):
        response = self.client.post("/api/bigdata/zones/gh01/z1/pump/on", json={"duration_s": 30})
        self.assertEqual((response.status_code, response.json()["status"]), (202, "pending"))
        self.assertEqual(json.loads(self.producer.records[0][2])["duration_s"], 30)
        status = self.client.get("/api/bigdata/commands/cmd-1")
        self.assertEqual((status.status_code, status.json()["status"]), (200, "pending"))
        self.assertEqual(self.client.get("/api/bigdata/commands/nope").status_code, 404)

    def test_default_duration_and_validation(self):
        self.assertEqual(self.client.post("/api/bigdata/zones/gh01/z1/pump/on").status_code, 202)
        self.assertEqual(json.loads(self.producer.records[0][2])["duration_s"], 60)
        self.assertEqual(self.client.post("/api/bigdata/zones/gh01/z1/pump/blink").status_code, 400)
        self.assertEqual(self.client.post("/api/bigdata/zones/x/z1/pump/on").status_code, 400)
        self.assertEqual(self.client.post("/api/bigdata/zones/gh01/z1/pump/on", json={"duration_s": 0}).status_code, 422)

    def test_kafka_unavailable_is_503(self):
        self.factory.override('pump_command_service', service(FakeProducer(error="down"), self.redis))
        self.assertEqual(self.client.post("/api/bigdata/zones/gh01/z1/pump/on").status_code, 503)


if __name__ == '__main__':
    unittest.main()
