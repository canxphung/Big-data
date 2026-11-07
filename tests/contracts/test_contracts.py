"""Contract checks: catalog invariants, status boundaries, fixture schema validation.

Run: python3 -m unittest discover -s tests/contracts   (uses jsonschema if installed for fixtures)
"""
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2] / 'packages' / 'contracts'
CATALOG = json.loads((ROOT / 'sensor_catalog.json').read_text(encoding='utf-8'))
BY_TYPE = {s['sensor_type']: s for s in CATALOG['sensors']}


def status(sensor_type, value):
    r = BY_TYPE[sensor_type]['status_rule']
    if (r['critical_below'] is not None and value < r['critical_below']) or        (r['critical_above'] is not None and value > r['critical_above']):
        return 'critical'
    if (r['normal_min'] is not None and value < r['normal_min']) or        (r['normal_max'] is not None and value > r['normal_max']):
        return 'warning'
    return 'normal'


class CatalogTest(unittest.TestCase):
    def test_ten_sensors_and_111_streams(self):
        self.assertEqual(len(BY_TYPE), 10)
        zone = [s for s in CATALOG['sensors'] if s['scope'] == 'zone']
        self.assertEqual(len(zone) * 12 + 3, 111)

    def test_rate(self):
        rate = sum((12 if s['scope'] == 'zone' else 3) / s['period_s'] for s in CATALOG['sensors'])
        self.assertAlmostEqual(rate, 16.7, places=1)

    def test_water_level_is_greenhouse_scope(self):
        self.assertEqual(BY_TYPE['water_level']['scope'], 'greenhouse')

    def test_temperature_boundaries(self):
        cases = {9.9: 'critical', 10: 'warning', 14.9: 'warning', 15: 'normal',
                 35: 'normal', 35.1: 'warning', 40: 'warning', 40.1: 'critical'}
        for v, exp in cases.items():
            self.assertEqual(status('temperature', v), exp, v)

    def test_humidity_and_soil_moisture_critical_high_not_warning(self):
        self.assertEqual(status('humidity', 91), 'critical')
        self.assertEqual(status('humidity', 85), 'warning')
        self.assertEqual(status('soil_moisture', 95), 'critical')

    def test_stale_after(self):
        self.assertEqual(BY_TYPE['water_flow']['stale_after_s'], 15)
        self.assertEqual(BY_TYPE['soil_ph']['stale_after_s'], 180)


class FixtureTest(unittest.TestCase):
    def test_sensor_fixtures(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest('jsonschema not installed')
        schema = json.loads((ROOT / 'schemas' / 'sensor_event.v1.schema.json').read_text(encoding='utf-8'))
        fixtures = json.loads((ROOT / 'fixtures' / 'sensor_events.json').read_text(encoding='utf-8'))
        for f in fixtures:
            errors = list(jsonschema.Draft202012Validator(schema).iter_errors(f['event']))
            self.assertEqual(not errors, f['expect'] == 'valid', f['id'])


if __name__ == '__main__':
    unittest.main()
