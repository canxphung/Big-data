"""Unit tests cho điểm nối core-operations nhận khuyến nghị tưới từ AI Service."""
import pathlib
import sys
import unittest
from unittest.mock import MagicMock

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.pump_commands import PumpCommandConflict, PumpCommandError  # noqa: E402
from src.core.control.irrigation_manager import IrrigationManager  # noqa: E402
from src.core.ports import DependencyUnavailable  # noqa: E402


class FakeConfig:
    def __init__(self, data=None):
        self.data = data or {}

    def get(self, key, default=None):
        return self.data.get(key, default)


class FakeRedisClient:
    def __init__(self):
        self.store = {}

    def set(self, key, value, expire=None):
        self.store[key] = value
        return True


def _make_manager(config_data=None):
    manager = IrrigationManager.__new__(IrrigationManager)
    manager.config = FakeConfig(config_data)
    manager.pump_controller = MagicMock()
    manager.scheduler = MagicMock()
    manager.decision_maker = MagicMock()
    manager.redis_client = FakeRedisClient()
    manager.redis_key_prefix = "ai:"
    return manager


class AIRecommendationCoreTest(unittest.TestCase):
    def setUp(self):
        from src.infrastructure import get_service_factory

        self.factory = get_service_factory()
        self.saved = dict(self.factory.services)

    def tearDown(self):
        self.factory.services.clear()
        self.factory.services.update(self.saved)

    def test_high_priority_zone_recommendation_dispatches_pump_command(self):
        pump_svc = MagicMock()
        pump_svc.send.return_value = {"command_id": "cmd-101", "status": "pending"}
        self.factory.override("pump_command_service", pump_svc)

        mgr = _make_manager({"control.ai_recommendation": {"enabled": False, "allowed_sources": ["ai_service"]}})
        result = mgr.process_ai_recommendation({
            "source": "ai_service",
            "priority": "high",
            "timestamp": "2026-12-21T06:00:00Z",
            "recommendation": {
                "greenhouse_id": "gh02",
                "zone_id": "z3",
                "should_irrigate": True,
                "duration_minutes": 8,
            },
        })
        self.assertTrue(result["success"])
        self.assertTrue(result["accepted"])
        self.assertEqual(result["action_taken"], "immediate_irrigation")
        self.assertEqual(result["command_ids"], ["cmd-101"])
        pump_svc.send.assert_called_once_with("gh02", "z3", "on", 480, actor="auto", audit_source="auto")

    def test_multi_zone_enabled_handles_partial_conflict_without_500(self):
        pump_svc = MagicMock()
        pump_svc.send.side_effect = [
            {"command_id": "cmd-z1", "status": "pending"},
            PumpCommandConflict("Zone gh01/z2 đang do user giữ", holder="user"),
        ]
        self.factory.override("pump_command_service", pump_svc)

        mgr = _make_manager({"control.ai_recommendation": {"enabled": True, "allowed_sources": ["ai_service"]}})
        result = mgr.process_ai_recommendation({
            "source": "ai_service",
            "priority": "normal",
            "timestamp": "2026-12-21T06:00:00Z",
            "recommendation": {
                "greenhouse_id": "gh01",
                "should_irrigate": True,
                "duration_minutes": 10,
                "zones": [
                    {"zone_id": "z1", "should_irrigate": True, "duration_minutes": 5},
                    {"zone_id": "z2", "should_irrigate": True, "duration_minutes": 7},
                    {"zone_id": "z3", "should_irrigate": False, "duration_minutes": 0},
                ],
            },
        })
        self.assertTrue(result["success"])
        self.assertEqual(result["action_taken"], "auto_irrigation")
        self.assertEqual(result["command_ids"], ["cmd-z1"])
        self.assertEqual(len(result["zone_results"]), 2)
        self.assertTrue(result["zone_results"][0]["success"])
        self.assertFalse(result["zone_results"][1]["success"])
        self.assertIn("user", result["zone_results"][1]["error"])

    def test_dependency_unavailable_returns_clean_failure(self):
        def raise_unavail():
            raise DependencyUnavailable("Kafka down")

        mgr = _make_manager({"control.ai_recommendation": {"enabled": True}})
        saved_fn = self.factory.create_pump_command_service
        self.factory.create_pump_command_service = raise_unavail
        try:
            result = mgr.process_ai_recommendation({
                "source": "ai_service",
                "priority": "high",
                "recommendation": {
                    "greenhouse_id": "gh01",
                    "zone_id": "z1",
                    "should_irrigate": True,
                    "duration_minutes": 5,
                },
            })
        finally:
            self.factory.create_pump_command_service = saved_fn

        self.assertFalse(result["success"])
        self.assertTrue(result["accepted"])
        self.assertEqual(result["action_taken"], "failed")
        self.assertIn("Kafka down", result["message"])

    def test_normal_priority_when_disabled_queues_in_redis_by_zone_and_default(self):
        mgr = _make_manager({"control.ai_recommendation": {"enabled": False}})
        rec = {"greenhouse_id": "gh01", "zone_id": "z4", "should_irrigate": True, "duration_minutes": 6}
        result = mgr.process_ai_recommendation({
            "source": "ai_service",
            "priority": "normal",
            "recommendation": rec,
        })
        self.assertTrue(result["success"])
        self.assertTrue(result["accepted"])
        self.assertEqual(result["action_taken"], "queued")
        self.assertIn("ai:ai_recommendation", mgr.redis_client.store)
        self.assertIn("ai:ai_recommendation:gh01:z4", mgr.redis_client.store)

    def test_route_passes_dict_from_pydantic_recommendation_model(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi chưa cài")
        from src.api.routes.control_routes import router
        from src.infrastructure.dependencies import get_irrigation_manager

        fake_mgr = MagicMock()
        fake_mgr.process_ai_recommendation.return_value = {"success": True, "accepted": True, "action_taken": "queued"}
        app = FastAPI()
        app.include_router(router, prefix="/api/control")
        app.dependency_overrides[get_irrigation_manager] = lambda: fake_mgr
        client = TestClient(app)

        resp = client.post("/api/control/recommendation", json={
            "source": "ai_service",
            "priority": "high",
            "timestamp": "2026-12-21T06:00:00Z",
            "recommendation": {"greenhouse_id": "gh01", "zone_id": "z1", "should_irrigate": True, "duration_minutes": 5},
        })
        self.assertEqual(resp.status_code, 200)
        passed = fake_mgr.process_ai_recommendation.call_args[0][0]
        self.assertIsInstance(passed, dict)
        self.assertEqual(passed["priority"], "high")
        self.assertEqual(passed["recommendation"]["zone_id"], "z1")


if __name__ == "__main__":
    unittest.main()
