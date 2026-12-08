"""Sensor integration tests trên stack thật (Redis có dữ liệu Spark); mặc định skip."""
import os
import unittest


@unittest.skipUnless(os.getenv("RUN_LIVE_TESTS") == "1", "Live sensor test cần RUN_LIVE_TESTS=1")
class LiveSensorTest(unittest.TestCase):
    def test_data_collectors(self):
        from src.core.data.collectors import (
            HumidityCollector,
            LightCollector,
            SoilMoistureCollector,
            TemperatureCollector,
        )
        collectors = [LightCollector(), TemperatureCollector(), HumidityCollector(), SoilMoistureCollector()]
        for collector in collectors:
            with self.subTest(collector=type(collector).__name__):
                reading = collector.collect_latest_data()
                self.assertIsNotNone(reading)
                self.assertIsNotNone(reading.value)

    def test_data_manager(self):
        from src.core.data import DataManager
        manager = DataManager()
        readings = manager.collect_all_latest_data()
        self.assertTrue(readings)
        snapshot = manager.get_environment_snapshot(collect_if_needed=False)
        self.assertIsNotNone(snapshot.timestamp)
        self.assertIsNotNone(snapshot.get_overall_status())


if __name__ == "__main__":
    unittest.main()
