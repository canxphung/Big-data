"""Regression F08: CRITICAL phải thắng WARNING ở các biên cao. Cần pydantic (skip nếu thiếu)."""
import importlib.util
import pathlib
import sys
import unittest

MODELS = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations' / 'src' / 'core' / 'data' / 'models.py'
TemperatureReading = None
try:
    # Nạp trực tiếp models.py (chỉ cần pydantic), tránh kéo theo package src.* (firebase, redis...).
    spec = importlib.util.spec_from_file_location('core_models', MODELS)
    core_models = importlib.util.module_from_spec(spec)
    sys.modules['core_models'] = core_models
    spec.loader.exec_module(core_models)
    HumidityReading = core_models.HumidityReading
    SensorStatus = core_models.SensorStatus
    SoilMoistureReading = core_models.SoilMoistureReading
    TemperatureReading = core_models.TemperatureReading
except ImportError:  # pydantic chưa cài
    SensorStatus = None

if SensorStatus:
    N, W, C = SensorStatus.NORMAL, SensorStatus.WARNING, SensorStatus.CRITICAL


@unittest.skipIf(TemperatureReading is None, 'core dependencies not installed')
class ThresholdTest(unittest.TestCase):
    def check(self, cls, cases):
        for v, exp in cases.items():
            self.assertEqual(cls(value=v).status, exp, (cls.__name__, v))

    def test_temperature(self):
        self.check(TemperatureReading, {9.9: C, 10: W, 15: N, 35: N, 36: W, 40: W, 45: C})

    def test_humidity(self):
        self.check(HumidityReading, {29: C, 30: W, 40: N, 80: N, 85: W, 90: W, 91: C})

    def test_soil_moisture(self):
        self.check(SoilMoistureReading, {19: C, 20: W, 30: N, 80: N, 85: W, 95: C})


if __name__ == '__main__':
    unittest.main()
