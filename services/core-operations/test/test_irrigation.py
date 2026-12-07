"""Irrigation integration/live tests; thao tác bơm có cờ an toàn riêng."""
import os
import time
import unittest
from datetime import datetime


@unittest.skipUnless(os.getenv("RUN_LIVE_TESTS") == "1", "Live irrigation test cần RUN_LIVE_TESTS=1")
class LiveIrrigationTest(unittest.TestCase):
    @unittest.skipUnless(os.getenv("RUN_PUMP_LIVE_TESTS") == "1",
                         "Bật bơm thật cần RUN_PUMP_LIVE_TESTS=1 trên stack test")
    def test_water_pump_controller(self):
        from src.adapters.cloud.actuators.water_pump import WaterPumpController
        pump = WaterPumpController()
        if pump.get_status()["is_on"]:
            self.assertTrue(pump.turn_off(source="test")["success"])
        self.assertTrue(pump.turn_on(duration=5, source="test")["success"])
        self.assertTrue(pump.get_status()["is_on"])
        time.sleep(7)
        self.assertFalse(pump.get_status()["is_on"])
        stats = pump.calculate_statistics()
        self.assertGreaterEqual(stats["total_runtime_seconds"], 0)

    def test_irrigation_scheduler_crud(self):
        from src.core.control.scheduling import IrrigationScheduler
        scheduler = IrrigationScheduler()
        initial = scheduler.get_schedules()
        result = scheduler.add_schedule({
            "name": "Integration test", "days": [datetime.now().strftime("%A").lower()],
            "start_time": datetime.now().strftime("%H:%M"), "duration": 10,
        })
        self.assertTrue(result["success"], result.get("message"))
        schedule_id = result["schedule"]["id"]
        try:
            self.assertTrue(scheduler.update_schedule(schedule_id, {"duration": 15})["success"])
        finally:
            self.assertTrue(scheduler.delete_schedule(schedule_id)["success"])
        self.assertEqual(len(scheduler.get_schedules()), len(initial))

    def test_irrigation_decision_maker(self):
        from src.core.control.irrigation import IrrigationDecisionMaker
        maker = IrrigationDecisionMaker()
        result = maker.enable_auto_irrigation(True)
        self.assertTrue(result["success"], result.get("message"))
        decision = maker.make_decision()
        self.assertIsInstance(decision, dict)
        self.assertIsInstance(maker.get_decision_history(), list)

    def test_irrigation_manager(self):
        from src.core.control import IrrigationManager
        manager = IrrigationManager()
        status = manager.get_system_status()
        self.assertIn("pump", status)
        history = manager.get_irrigation_history()
        self.assertIn("irrigation_events", history)
        self.assertIsInstance(manager.trigger_manual_decision(), dict)


if __name__ == "__main__":
    unittest.main()
