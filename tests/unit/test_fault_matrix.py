import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("fault_matrix", ROOT / "scripts" / "fault_matrix.py")
fm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fm)


class FaultMatrixHelpersTest(unittest.TestCase):
    def test_parse_mqtt_verify_output(self):
        sample = """
Quan sát MQTT 'greenhouse/+/+/sensor/+' trong 110s ...
MQTT: 1842 tin, 1842 định danh. Đọc Kafka 'iot.sensor.raw' ...
Kafka: đọc 1910 record từ watermark lúc bắt đầu; khớp 1842/1842 định danh.
Thiếu: 0  Trùng (at-least-once): 3  Payload không parse được: 0
Độ trễ thiết bị → bridge (ingest_time − event_time): p50=11ms p99=34ms max=89ms
OK: không thiếu tin nào.
"""
        parsed = fm.parse_mqtt_verify_output(sample)
        self.assertEqual(parsed["mqtt_total"], 1842)
        self.assertEqual(parsed["mqtt_unique"], 1842)
        self.assertEqual(parsed["kafka_matched"], 1842)
        self.assertEqual(parsed["missing"], 0)
        self.assertEqual(parsed["duplicates"], 3)
        self.assertEqual(parsed["ingest_lag_ms"], {"p50": 11.0, "p99": 34.0, "max": 89.0})

    def test_compare_latest_non_regressing(self):
        before = {
            "gh:gh01:z:z1:latest:temperature": "2026-12-08T06:00:00.000Z",
            "gh:gh01:water_level:latest": "2026-12-08T06:00:05.000Z",
        }
        after_ok = {
            "gh:gh01:z:z1:latest:temperature": "2026-12-08T06:02:10.000Z",
            "gh:gh01:water_level:latest": "2026-12-08T06:00:05.000Z",
        }
        self.assertEqual(fm.compare_latest_non_regressing(before, after_ok), [])
        after_bad = {
            "gh:gh01:z:z1:latest:temperature": "2026-12-08T05:59:59.000Z",
        }
        reg = fm.compare_latest_non_regressing(before, after_bad)
        self.assertEqual(len(reg), 2)

    def test_extract_last_json(self):
        raw = "Spark WARN {noise} log...\n{\n  \"rows\": 120,\n  \"ok\": true\n}\n"
        self.assertEqual(fm.extract_last_json(raw), {"rows": 120, "ok": True})


if __name__ == "__main__":
    unittest.main()
