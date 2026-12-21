"""Kịch bản demo qua API core. Không kết nối MQTT, Redis hoặc thiết bị thật."""
import os
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "services/core-operations"))


class SimulatorRoutesTest(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from src.api.routes import simulator_routes as routes

        app = FastAPI()
        app.include_router(routes.router, prefix="/api/simulator")
        self.client = TestClient(app)
        self.path = "/api/simulator/faults/gh01/z2"
        self.env = patch.dict(os.environ, {"SIM_FAULT_COMMANDS": "true", "SIM_FAULT_UI": "true"})
        self.env.start()
        self.addCleanup(self.env.stop)
        factory = patch.object(routes, "get_service_factory")
        self.latest = factory.start().return_value.create_time_series_repository.return_value.get_latest
        self.addCleanup(factory.stop)
        self.latest.return_value = SimpleNamespace(source="simulator", quality="valid", value=25, event_time=datetime.now(timezone.utc))
        publisher = patch.object(routes, "publish")
        self.publish = publisher.start()
        self.addCleanup(publisher.stop)

    def test_disabled_by_default_or_sim_commands_disabled(self):
        for key in ("SIM_FAULT_UI", "SIM_FAULT_COMMANDS"):
            with patch.dict(os.environ):
                del os.environ[key]
                self.assertFalse(self.client.get("/api/simulator/faults").json()["enabled"])
                self.assertEqual(self.client.post(self.path, json={"fault": "spike"}).status_code, 403)
        self.latest.assert_not_called()
        self.publish.assert_not_called()

    def test_only_sensor_scenarios_are_forwarded_and_parameters_are_bounded(self):
        types = self.client.get("/api/simulator/faults").json()["sensor_types"]
        self.assertIn("humidity", types)
        self.assertNotIn("water_flow", types)
        for fault, extra in (("dropout", {"duration_s": 45}), ("spike", {"extreme": True, "sensor_type": "humidity"}),
                             ("stuck", {"sensor_type": "humidity", "duration_s": 720})):
            response = self.client.post(self.path, json={"fault": fault, "sensor_type": "humidity"})
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()["status"], "published")
            self.publish.assert_called_with({"fault": fault, "greenhouse_id": "gh01", "zone_id": "z2", **extra})

    def test_invalid_input_never_reaches_mqtt(self):
        for invalid in ({"fault": "pump_fault"}, {"fault": "dropout", "duration_s": -1},
                        {"fault": "spike", "topic": "other"}, {"fault": "spike", "sensor_type": "water_level"}):
            self.assertEqual(self.client.post(self.path, json=invalid).status_code, 422)
        self.assertEqual(self.client.post(self.path + "bad", json={"fault": "spike"}).status_code, 400)
        self.publish.assert_not_called()

    def test_stale_missing_or_non_simulator(self):
        now = datetime.now(timezone.utc)
        for source, timestamp in (("device", now), ("replay", now), ("simulator", now - timedelta(hours=1))):
            self.latest.return_value = SimpleNamespace(source=source, quality="valid", value=25, event_time=timestamp)
            self.assertEqual(self.client.post(self.path, json={"fault": "spike"}).status_code, 409)
        for value in (None, float("nan")):
            self.latest.return_value = SimpleNamespace(source="simulator", quality="valid", value=value, event_time=now)
            self.assertEqual(self.client.post(self.path, json={"fault": "spike"}).status_code, 409)
        self.latest.return_value = None
        self.assertEqual(self.client.post(self.path, json={"fault": "spike"}).status_code, 409)
        self.publish.assert_not_called()

    def test_broker_failure_not_reported_as_published(self):
        self.publish.side_effect = TimeoutError("private detail")
        response = self.client.post(self.path, json={"fault": "dropout"})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private detail", response.text)
