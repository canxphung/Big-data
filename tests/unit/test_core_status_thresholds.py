"""Status theo catalog: CRITICAL thắng WARNING ở biên (F08), ánh sáng theo giờ địa phương. Cần pydantic."""
import importlib.util
import json
import pathlib
import sys
import unittest
from datetime import datetime, timezone

MODELS = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations' / 'src' / 'core' / 'data' / 'models.py'
TemperatureReading = None
try:
    # Nạp trực tiếp models.py (chỉ cần pydantic), tránh kéo theo package src.* (firebase, redis...).
    spec = importlib.util.spec_from_file_location('core_models', MODELS)
    core_models = importlib.util.module_from_spec(spec)
    sys.modules['core_models'] = core_models
    spec.loader.exec_module(core_models)
    HumidityReading = core_models.HumidityReading
    CatalogSensorReading = core_models.CatalogSensorReading
    LightReading = core_models.LightReading
    SensorType = core_models.SensorType
    SensorStatus = core_models.SensorStatus
    SoilMoistureReading = core_models.SoilMoistureReading
    TemperatureReading = core_models.TemperatureReading
except ImportError:  # pydantic chưa cài
    SensorStatus = None

if SensorStatus:
    N, W, C = SensorStatus.NORMAL, SensorStatus.WARNING, SensorStatus.CRITICAL

CATALOG = json.loads((MODELS.parents[5] / 'packages' / 'contracts' / 'sensor_catalog.json').read_text(encoding='utf-8'))
NOON_VN = datetime(2026, 12, 5, 5, 0, tzinfo=timezone.utc)  # 12:00 Asia/Ho_Chi_Minh


def contract_status(rule, value):
    """Bản tham chiếu của quy tắc trong build_catalog.py (giống tests/contracts)."""
    if (rule['critical_below'] is not None and value < rule['critical_below']) or \
            (rule['critical_above'] is not None and value > rule['critical_above']):
        return 'critical'
    if (rule['normal_min'] is not None and value < rule['normal_min']) or \
            (rule['normal_max'] is not None and value > rule['normal_max']):
        return 'warning'
    return 'normal'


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

    def test_every_static_sensor_matches_catalog_rule(self):
        for sensor in CATALOG['sensors']:
            rule = sensor['status_rule']
            if rule['type'] != 'static':
                continue
            bounds = [b for b in (rule['critical_below'], rule['normal_min'], rule['normal_max'],
                                  rule['critical_above']) if b is not None]
            for value in sorted({x + d for x in bounds for d in (-0.1, 0, 0.1)}):
                reading = CatalogSensorReading(sensor_type=sensor['sensor_type'], value=value, timestamp=NOON_VN)
                self.assertEqual(reading.status.value, contract_status(rule, value), (sensor['sensor_type'], value))

    def test_light_follows_local_active_hours(self):
        # 07:00–17:00 giờ nhà kính (catalog topology.timezone); đầu khung tính, cuối khung không tính.
        cases = [(datetime(2026, 12, 4, 19, 30, tzinfo=timezone.utc), 0, N),   # 02:30, ban đêm
                 (NOON_VN, 20, C), (NOON_VN, 150, W), (NOON_VN, 500, N),
                 (datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc), 20, C),    # 07:00
                 (datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc), 20, N)]   # 17:00
        for ts, value, expected in cases:
            self.assertEqual(LightReading(value=value, timestamp=ts).status, expected, (ts, value))

    def test_non_static_rule_keeps_reported_status(self):
        flow = CatalogSensorReading(sensor_type=SensorType.WATER_FLOW, value=0.0, status='unknown')
        self.assertEqual(flow.status, SensorStatus.UNKNOWN)


if __name__ == '__main__':
    unittest.main()
