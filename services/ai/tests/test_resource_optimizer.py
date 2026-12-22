"""Real tests for ResourceOptimizer across all 10 sensors."""
import os
import sys
import unittest

AI_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if AI_ROOT not in sys.path:
    sys.path.insert(0, AI_ROOT)

import config.config as app_config  # noqa: E402
from src.core.resource_optimizer import ResourceOptimizer  # noqa: E402


class ResourceOptimizerTest(unittest.TestCase):
    def setUp(self):
        self.optimizer = ResourceOptimizer(app_config)

    def test_water_tank_critical_low_blocks_irrigation(self):
        sensors = {
            "soil_moisture": 18.0,
            "temperature": 33.0,
            "humidity": 42.0,
            "light": 8000.0,
            "co2": 700.0,
            "soil_temperature": 25.0,
            "soil_ph": 6.4,
            "soil_ec": 1.8,
            "water_level": 10.0,
            "water_flow": 0.0,
        }
        rec = self.optimizer.optimize_schedule(sensors, ["tomato"])
        self.assertFalse(rec["should_irrigate"])
        self.assertEqual(rec["blocked_reason"], "water_tank_critical_low")
        self.assertEqual(rec["duration_minutes"], 0.0)
        self.assertTrue(any(a["sensor_type"] == "water_level" and a["severity"] == "critical" for a in rec["advisories"]))

    def test_low_water_tank_warning_caps_duration_by_half(self):
        base = {
            "soil_moisture": 22.0,
            "temperature": 31.0,
            "humidity": 48.0,
            "light": 6000.0,
            "water_level": 75.0,
        }
        full_rec = self.optimizer.optimize_schedule(base, ["tomato"])
        low_rec = self.optimizer.optimize_schedule({**base, "water_level": 22.0}, ["tomato"])
        self.assertTrue(full_rec["should_irrigate"])
        self.assertTrue(low_rec["should_irrigate"])
        self.assertLessEqual(low_rec["duration_minutes"], round(full_rec["duration_minutes"] * 0.5 + 0.1, 1))
        self.assertTrue(any(a["sensor_type"] == "water_level" and a["severity"] == "warning" for a in low_rec["advisories"]))

    def test_advisories_for_ph_ec_and_leak_alerts(self):
        sensors = {
            "soil_moisture": 55.0,
            "temperature": 26.0,
            "humidity": 60.0,
            "soil_ph": 4.7,
            "soil_ec": 3.5,
            "water_level": 65.0,
            "water_flow": 2.4,
        }
        alerts = [{"rule": "leak", "sensor_type": "water_flow", "zone_id": "z1"}]
        rec = self.optimizer.optimize_schedule(sensors, ["tomato"], pump_state="off", active_alerts=alerts)
        adv_sensors = {a["sensor_type"] for a in rec["advisories"]}
        self.assertIn("soil_ph", adv_sensors)
        self.assertIn("soil_ec", adv_sensors)
        self.assertIn("water_flow", adv_sensors)

    def test_calculate_water_savings_uses_flow_rate_without_crashing(self):
        current = {"zones": [{"should_irrigate": True, "duration_minutes": 15}]}
        optimized = {"zones": [{"should_irrigate": True, "duration_minutes": 10}]}
        savings = self.optimizer.calculate_water_savings(current, optimized, flow_rate_l_min=8.0)
        self.assertEqual(savings["current_water_usage"], 120.0)
        self.assertEqual(savings["optimized_water_usage"], 80.0)
        self.assertEqual(savings["saved_water_liters"], 40.0)
        self.assertAlmostEqual(savings["saved_percentage"], 33.3, places=1)


if __name__ == "__main__":
    unittest.main()
