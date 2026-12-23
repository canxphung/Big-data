"""Cấu hình tưới tự động (/control/auto): kiểm tra hợp lệ, lưu, và nạp lại sau khi khởi động lại.

Trước đây cấu hình chỉ được ghi mà không đọc lại, nên mỗi lần deploy/restart lại về mặc định (tắt, 20/30/50).
Chạy offline: document store và Redis là bản giả trong bộ nhớ.
"""
import pathlib
import sys
import unittest
from unittest.mock import MagicMock, patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.pump_commands import MAX_DURATION_S  # noqa: E402
from src.core.control.irrigation.decision_maker import (  # noqa: E402
    CONFIG_PATH, IrrigationDecisionMaker, validate_auto_config,
)

from test_core_ports import FakeConfig, FakeRedis, MemoryDocumentStore  # noqa: E402

DEFAULT_THRESHOLDS = {"critical": 20.0, "low": 30.0, "optimal": 50.0}
DEFAULT_DURATIONS = {"light": 60, "normal": 180, "heavy": 300}


class FailingStore(MemoryDocumentStore):
    def set(self, path, data):
        raise ConnectionError("redis down")


def new_maker(store):
    """Một tiến trình mới: bỏ singleton cũ để __init__ chạy lại như sau khi restart."""
    IrrigationDecisionMaker._instance = None
    return IrrigationDecisionMaker(
        data_manager=MagicMock(), environment_analyzer=MagicMock(), pump_controller=MagicMock(),
        document_store=store, redis_client=FakeRedis(), config=FakeConfig())


class AutoConfigTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, IrrigationDecisionMaker, "_instance", None)

    def test_validation_rules(self):
        self.assertIsNone(validate_auto_config(DEFAULT_THRESHOLDS, DEFAULT_DURATIONS, 900))
        self.assertIsNone(validate_auto_config({"critical": 0, "low": 50, "optimal": 100}, DEFAULT_DURATIONS, 60))
        bad = [
            ({**DEFAULT_THRESHOLDS, "low": 20.0}, DEFAULT_DURATIONS, 900),          # không tăng dần
            ({**DEFAULT_THRESHOLDS, "optimal": 101}, DEFAULT_DURATIONS, 900),       # quá 100
            ({**DEFAULT_THRESHOLDS, "critical": -1}, DEFAULT_DURATIONS, 900),
            ({**DEFAULT_THRESHOLDS, "low": float("nan")}, DEFAULT_DURATIONS, 900),
            ({**DEFAULT_THRESHOLDS, "low": True}, DEFAULT_DURATIONS, 900),          # bool không phải số
            ({"critical": 20, "low": 30}, DEFAULT_DURATIONS, 900),                  # thiếu khóa
            (DEFAULT_THRESHOLDS, {**DEFAULT_DURATIONS, "heavy": MAX_DURATION_S + 1}, 900),
            (DEFAULT_THRESHOLDS, {**DEFAULT_DURATIONS, "light": 0}, 900),
            (DEFAULT_THRESHOLDS, DEFAULT_DURATIONS, 59),
        ]
        for thresholds, durations, interval in bad:
            with self.subTest(thresholds=thresholds, durations=durations, interval=interval):
                self.assertIsInstance(validate_auto_config(thresholds, durations, interval), str)

    def test_saved_thresholds_and_switch_survive_a_restart(self):
        store = MemoryDocumentStore()
        maker = new_maker(store)
        self.assertFalse(maker.is_auto_irrigation_enabled())
        self.assertTrue(maker.enable_auto_irrigation(True)["success"])
        result = maker.update_configuration({"moisture_thresholds": {"critical": 25, "low": 35}})
        self.assertTrue(result["success"], result)
        self.assertEqual(result["config"]["moisture_thresholds"], {"critical": 25.0, "low": 35.0, "optimal": 50.0})

        restarted = new_maker(store)
        self.assertIsNot(restarted, maker)
        self.assertTrue(restarted.is_auto_irrigation_enabled())
        self.assertEqual(restarted.moisture_thresholds, {"critical": 25.0, "low": 35.0, "optimal": 50.0})
        self.assertEqual(restarted.watering_durations, DEFAULT_DURATIONS)

        self.assertTrue(restarted.enable_auto_irrigation(False)["success"])
        self.assertFalse(new_maker(store).is_auto_irrigation_enabled())

    def test_reads_config_saved_by_the_old_code(self):
        # Bản cũ ghi enabled vào config/auto_irrigation_enabled, tức khóa con của cùng document trong store dạng cây.
        store = MemoryDocumentStore()
        store.set(CONFIG_PATH, {"auto_irrigation_enabled": True, "min_decision_interval": 600,
                                "moisture_thresholds": {"critical": 15, "low": 28, "optimal": 45},
                                "watering_durations": {"light": 30, "normal": 120, "heavy": 240}})
        maker = new_maker(store)
        self.assertTrue(maker.enabled)
        self.assertEqual(maker.min_decision_interval, 600)
        self.assertEqual(maker.moisture_thresholds, {"critical": 15.0, "low": 28.0, "optimal": 45.0})
        self.assertEqual(maker.watering_durations, {"light": 30, "normal": 120, "heavy": 240})

    def test_invalid_stored_values_fall_back_to_defaults_but_keep_the_switch(self):
        store = MemoryDocumentStore()
        store.set(CONFIG_PATH, {"auto_irrigation_enabled": True,
                                "moisture_thresholds": {"critical": 60, "low": 30, "optimal": 50}})
        maker = new_maker(store)
        self.assertTrue(maker.enabled)
        self.assertEqual(maker.moisture_thresholds, DEFAULT_THRESHOLDS)

    def test_store_down_at_startup_keeps_defaults(self):
        store = MemoryDocumentStore()
        store.get = MagicMock(side_effect=ConnectionError("redis down"))
        maker = new_maker(store)
        self.assertFalse(maker.enabled)
        self.assertEqual(maker.moisture_thresholds, DEFAULT_THRESHOLDS)

    def test_invalid_update_changes_nothing(self):
        store = MemoryDocumentStore()
        maker = new_maker(store)
        result = maker.update_configuration({"moisture_thresholds": {"low": 10}})
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "invalid")
        self.assertIn("Nguy cấp < Thấp < Tối ưu", result["message"])
        self.assertEqual(maker.moisture_thresholds, DEFAULT_THRESHOLDS)
        self.assertNotIn(CONFIG_PATH, store.data)

    def test_storage_failure_changes_nothing(self):
        maker = new_maker(FailingStore())
        result = maker.enable_auto_irrigation(True)
        self.assertEqual((result["success"], result["error"], result["enabled"]), (False, "storage", False))
        self.assertFalse(maker.enabled)
        result = maker.update_configuration({"moisture_thresholds": {"critical": 10}})
        self.assertEqual((result["success"], result["error"]), (False, "storage"))
        self.assertEqual(maker.moisture_thresholds, DEFAULT_THRESHOLDS)


class AutoConfigRouteTest(unittest.TestCase):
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
        app.dependency_overrides[control_routes.get_irrigation_manager] = lambda: MagicMock()
        cls.client = TestClient(app)

    def test_invalid_thresholds_return_400_with_a_readable_message(self):
        with patch.object(self.routes, "IrrigationDecisionMaker") as maker:
            maker.return_value.update_configuration.return_value = {
                "success": False, "error": "invalid", "message": "Ngưỡng phải tăng dần."}
            response = self.client.put("/api/control/auto", json={"moisture_thresholds": {"low": 10}})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "Ngưỡng phải tăng dần.")
        maker.return_value.update_configuration.assert_called_once_with({"moisture_thresholds": {"low": 10.0}})

    def test_storage_failures_return_503(self):
        with patch.object(self.routes, "IrrigationDecisionMaker") as maker:
            maker.return_value.update_configuration.return_value = {
                "success": False, "error": "storage", "message": "Không lưu được."}
            maker.return_value.enable_auto_irrigation.return_value = {
                "success": False, "error": "storage", "message": "Không lưu được.", "enabled": False}
            self.assertEqual(self.client.put("/api/control/auto", json={"enabled": True}).status_code, 503)
            self.assertEqual(self.client.post("/api/control/auto/enable").status_code, 503)

    def test_enable_and_disable_reach_the_decision_maker(self):
        with patch.object(self.routes, "IrrigationDecisionMaker") as maker:
            maker.return_value.enable_auto_irrigation.side_effect = lambda on: {"success": True, "enabled": on}
            self.assertEqual(self.client.post("/api/control/auto/enable").json()["enabled"], True)
            self.assertEqual(self.client.post("/api/control/auto/disable").json()["enabled"], False)
            self.assertEqual(self.client.post("/api/control/auto/explode").status_code, 400)


if __name__ == "__main__":
    unittest.main()
