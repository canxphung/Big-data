"""Tests for canonical 10-sensor catalog loader and status evaluation."""
import os
import sys
import unittest
from datetime import datetime, timezone

AI_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if AI_ROOT not in sys.path:
    sys.path.insert(0, AI_ROOT)

from src.core.catalog import (  # noqa: E402
    evaluate_sensor_status,
    get_all_sensor_types,
    get_catalog_version,
    get_default_greenhouses,
    get_default_zones,
    get_greenhouse_sensor_types,
    get_zone_sensor_types,
    load_plant_profiles,
    normalize_sensor_dict,
    normalize_sensor_type,
)


class CatalogTest(unittest.TestCase):
    def test_loads_canonical_10_sensors_and_3x4_topology(self):
        self.assertEqual(get_catalog_version(), "1.1.0")
        all_sensors = get_all_sensor_types()
        self.assertEqual(len(all_sensors), 10)
        self.assertEqual(len(get_zone_sensor_types()), 9)
        self.assertEqual(get_greenhouse_sensor_types(), ["water_level"])
        self.assertEqual(get_default_greenhouses(), ["gh01", "gh02", "gh03"])
        self.assertEqual(get_default_zones(), ["z1", "z2", "z3", "z4"])

    def test_aliases_normalize_correctly(self):
        self.assertEqual(normalize_sensor_type("light_level"), "light")
        self.assertEqual(normalize_sensor_type("moisture"), "soil_moisture")
        self.assertEqual(normalize_sensor_type("soil"), "soil_moisture")
        normalized = normalize_sensor_dict({"light_level": 1200, "moisture": 42, "temperature": 26})
        self.assertEqual(normalized["light"], 1200)
        self.assertEqual(normalized["soil_moisture"], 42)
        self.assertEqual(normalized["temperature"], 26)

    def test_critical_evaluated_before_warning_and_inclusive_normal_bounds(self):
        # temperature: normal [15, 35], critical < 10 or > 40
        self.assertEqual(evaluate_sensor_status("temperature", 9.9), "critical")
        self.assertEqual(evaluate_sensor_status("temperature", 10.0), "warning")
        self.assertEqual(evaluate_sensor_status("temperature", 15.0), "normal")
        self.assertEqual(evaluate_sensor_status("temperature", 35.0), "normal")
        self.assertEqual(evaluate_sensor_status("temperature", 40.0), "warning")
        self.assertEqual(evaluate_sensor_status("temperature", 40.1), "critical")

        # water_level: normal_min 30, critical_below 15
        self.assertEqual(evaluate_sensor_status("water_level", 14.9), "critical")
        self.assertEqual(evaluate_sensor_status("water_level", 15.0), "warning")
        self.assertEqual(evaluate_sensor_status("water_level", 30.0), "normal")

    def test_light_active_hours_asia_ho_chi_minh(self):
        noon_vn = datetime(2026, 12, 5, 5, 0, tzinfo=timezone.utc)  # 12:00 VN
        night_vn = datetime(2026, 12, 4, 19, 30, tzinfo=timezone.utc)  # 02:30 VN
        self.assertEqual(evaluate_sensor_status("light", 20.0, event_time=noon_vn), "critical")
        self.assertEqual(evaluate_sensor_status("light", 150.0, event_time=noon_vn), "warning")
        self.assertEqual(evaluate_sensor_status("light", 500.0, event_time=noon_vn), "normal")
        self.assertEqual(evaluate_sensor_status("light", 0.0, event_time=night_vn), "normal")

    def test_water_flow_pump_cross_rule(self):
        self.assertEqual(evaluate_sensor_status("water_flow", 1.2, pump_state="off"), "warning")
        self.assertEqual(evaluate_sensor_status("water_flow", 0.0, pump_state="off"), "normal")
        self.assertEqual(evaluate_sensor_status("water_flow", 0.1, pump_state="on"), "critical")
        self.assertEqual(evaluate_sensor_status("water_flow", 8.0, pump_state="on"), "normal")
        self.assertEqual(evaluate_sensor_status("water_flow", 0.0, pump_state=None), "unknown")

    def test_plant_profiles_loaded_from_config(self):
        profiles = load_plant_profiles(force_reload=True)
        for crop in ("tomato", "cucumber", "lettuce", "pepper", "strawberry", "default"):
            self.assertIn(crop, profiles)
            self.assertIn("optimal_ph_range", profiles[crop])
            self.assertIn("optimal_ec_range", profiles[crop])


if __name__ == "__main__":
    unittest.main()
