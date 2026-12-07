"""Analyzer tests dùng assertion; chỉ test dữ liệu thật mới cần live stack."""
import os
import unittest
from datetime import datetime, timezone

from src.core.data.models import (
    EnvironmentSnapshot,
    HumidityReading,
    LightReading,
    SoilMoistureReading,
    TemperatureReading,
)
from src.core.environment import EnvironmentAnalyzer
from src.core.environment.analyzers import (
    HumidityAnalyzer,
    LightAnalyzer,
    SoilMoistureAnalyzer,
    TemperatureAnalyzer,
)


class AnalyzerTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)

    def test_individual_analyzers_return_expected_assessments(self):
        cases = [
            (SoilMoistureAnalyzer(), SoilMoistureReading(value=15.0, timestamp=self.now)),
            (TemperatureAnalyzer(), TemperatureReading(value=38.0, timestamp=self.now)),
            (HumidityAnalyzer(), HumidityReading(value=25.0, timestamp=self.now)),
            (LightAnalyzer(), LightReading(value=100.0, timestamp=self.now)),
        ]
        for analyzer, reading in cases:
            with self.subTest(sensor=reading.sensor_type):
                result = analyzer.analyze(reading)
                self.assertIsInstance(result, dict)
                self.assertTrue(result)

    def test_dry_and_normal_snapshots_have_different_recommendations(self):
        analyzer = EnvironmentAnalyzer()
        dry = EnvironmentSnapshot(
            timestamp=self.now,
            light=LightReading(value=8000.0, timestamp=self.now),
            temperature=TemperatureReading(value=35.0, timestamp=self.now),
            humidity=HumidityReading(value=30.0, timestamp=self.now),
            soil_moisture=SoilMoistureReading(value=18.0, timestamp=self.now),
        )
        normal = EnvironmentSnapshot(
            timestamp=self.now,
            light=LightReading(value=3000.0, timestamp=self.now),
            temperature=TemperatureReading(value=25.0, timestamp=self.now),
            humidity=HumidityReading(value=60.0, timestamp=self.now),
            soil_moisture=SoilMoistureReading(value=50.0, timestamp=self.now),
        )
        dry_result = analyzer.analyze_snapshot(dry)
        normal_result = analyzer.analyze_snapshot(normal)
        self.assertTrue(dry_result["irrigation_recommendation"]["needs_water"])
        self.assertFalse(normal_result["irrigation_recommendation"]["needs_water"])
        self.assertIn(dry_result["irrigation_recommendation"]["recommended_water_amount"],
                      ("light", "moderate", "heavy"))
        self.assertEqual(normal_result["irrigation_recommendation"]["recommended_water_amount"], "none")
        self.assertIsInstance(dry_result["action_items"], list)

    @unittest.skipUnless(os.getenv("RUN_LIVE_TESTS") == "1", "Live sensor test cần RUN_LIVE_TESTS=1")
    def test_real_data_analysis(self):
        from src.core.data import DataManager
        readings = DataManager().collect_all_latest_data()
        self.assertTrue(readings, "Không có dữ liệu cảm biến live")
        snapshot = DataManager().get_environment_snapshot(collect_if_needed=False)
        result = EnvironmentAnalyzer().analyze_snapshot(snapshot)
        self.assertIn("irrigation_recommendation", result)


if __name__ == "__main__":
    unittest.main()
