"""Luật cảnh báo Q4 (bigdata/spark/streaming/alert_rules.py): Python thuần, không cần Spark."""
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

from streaming.alert_rules import DeviceAlerts, alert_id, iso  # noqa: E402

CATALOG = {s["sensor_type"]: s for s in json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text())["sensors"]}
T0 = 1_796_000_000_000  # epoch ms


def reading(ts, value, status="normal", quality="valid", error_reason=None):
    return {"kind": "reading", "ts": ts, "value": value, "status": status, "quality": quality,
            "error_reason": error_reason}


def device(sensor="temperature", zone="z1"):
    return DeviceAlerts("gh01", None if CATALOG[sensor]["scope"] == "greenhouse" else zone, sensor, CATALOG[sensor])


def roundtrip(d):
    """Như Spark: trạng thái đi qua JSON giữa các micro-batch."""
    return DeviceAlerts(d.greenhouse_id, d.zone_id, d.sensor_type, d.d, d.state_json())


class ThresholdTest(unittest.TestCase):
    def test_opens_after_three_readings_escalates_and_resolves_with_one_id(self):
        d = device()
        self.assertEqual(d.process([reading(T0, 36, "warning"), reading(T0 + 5000, 36.2, "warning")]), [])  # chống nháy
        opened = d.process([reading(T0 + 10000, 36.4, "warning")])
        self.assertEqual([(e["transition"], e["severity"], e["threshold"]) for e in opened], [("opened", "warning", 35)])
        self.assertEqual(opened[0]["started_at"], iso(T0))  # bản ghi đầu tiên ở mức mới
        d = roundtrip(d)
        changed = d.process([reading(T0 + i * 5000, 41, "critical") for i in range(3, 6)])
        self.assertEqual([(e["transition"], e["severity"], e["threshold"]) for e in changed], [("changed", "critical", 40)])
        resolved = d.process([reading(T0 + i * 5000, 25, "normal") for i in range(6, 9)])
        self.assertEqual([(e["transition"], e["resolved"]) for e in resolved], [("resolved", True)])
        self.assertEqual({opened[0]["alert_id"], changed[0]["alert_id"], resolved[0]["alert_id"]},
                         {alert_id("gh01-z1-temperature", "threshold", T0)})

    def test_flapping_value_does_not_spam(self):
        d = device("humidity")
        statuses = ["warning", "normal"] * 10  # nháy quanh 80 %
        out = d.process([reading(T0 + i * 5000, 80.5 if s == "warning" else 79.5, s) for i, s in enumerate(statuses)])
        self.assertEqual(out, [])

    def test_late_and_duplicate_readings_are_ignored(self):
        d = device()
        d.process([reading(T0 + i * 5000, 36, "warning") for i in range(3)])
        self.assertEqual(d.process([reading(T0 - 60000, 25, "normal")] * 3), [])  # cũ hơn bản đã xử lý


class QualityRulesTest(unittest.TestCase):
    def test_out_of_range_opens_and_valid_reading_resolves(self):
        d = device()
        out = d.process([reading(T0, 200, quality="invalid", error_reason="out_of_range")])
        self.assertEqual([(e["rule"], e["transition"], e["threshold"]) for e in out], [("out_of_range", "opened", 80)])
        self.assertEqual(d.process([reading(T0 + 5000, None, quality="invalid", error_reason="unit_mismatch")]), [])
        self.assertEqual([e["transition"] for e in d.process([reading(T0 + 10000, 25)])], ["resolved"])

    def test_stuck_sensor_but_not_values_clamped_at_bounds(self):
        d = device("soil_ph")
        out = d.process([reading(T0 + i * 60000, 6.3) for i in range(10)])
        self.assertEqual([(e["rule"], e["transition"]) for e in out], [("stuck_sensor", "opened")])
        self.assertEqual([e["transition"] for e in d.process([reading(T0 + 10 * 60000, 6.31)])], ["resolved"])
        light = device("light")  # 0 lux ban đêm là cận dưới hợp lệ
        self.assertEqual(light.process([reading(T0 + i * 5000, 0.0) for i in range(20)]), [])
        tank = device("water_level")  # bồn đầy kẹt ở 100 %
        self.assertEqual(tank.process([reading(T0 + i * 10000, 100.0) for i in range(20)]), [])

    def test_device_silent_on_timeout_and_recovery(self):
        d = device()
        self.assertEqual(d.on_timeout(), [])  # chưa từng thấy thiết bị
        d.process([reading(T0, 25)])
        d = roundtrip(d)
        out = d.on_timeout()
        self.assertEqual([(e["rule"], e["transition"], e["started_at"]) for e in out],
                         [("device_silent", "opened", iso(T0))])
        self.assertEqual(d.on_timeout(), [])  # không phát lại khi vẫn im lặng
        back = d.process([reading(T0 + 120000, 25)])
        self.assertEqual([(e["rule"], e["transition"]) for e in back], [("device_silent", "resolved")])


class PumpRulesTest(unittest.TestCase):
    def flow(self, d, start_s, end_s, value, step_s=2):
        # Nhiễu đo nhỏ như dữ liệu thật; giá trị hằng tuyệt đối sẽ (đúng) bị coi là stuck_sensor.
        noise = (lambda s: 0.0) if value == 0 else (lambda s: ((s // step_s) % 3 - 1) * 0.05)
        return d.process([reading(T0 + s * 1000, value + noise(s), "unknown") for s in range(start_s, end_s, step_s)])

    def test_pump_on_without_flow_is_critical_within_a_minute(self):
        d = device("water_flow")
        d.process([{"kind": "pump", "ts": T0, "pump_state": "on"}])
        out = []
        for second in range(0, 120, 2):
            fired = d.process([reading(T0 + second * 1000, 0.0, "unknown")])
            if fired:
                out.append((second, fired))
                break
        self.assertTrue(out, "không phát hiện pump_no_flow")
        second, events = out[0]
        self.assertLessEqual(second, 60)  # nghiệm thu P3: ≤ 1 phút
        self.assertEqual([(e["rule"], e["severity"], e["value"]) for e in events], [("pump_no_flow", "critical", 0.0)])

    def test_normal_irrigation_and_leak(self):
        d = device("water_flow")
        d.process([{"kind": "pump", "ts": T0, "pump_state": "on"}])
        self.assertEqual(self.flow(d, 0, 120, 8.0), [])  # bơm chạy, có lưu lượng: bình thường
        d.process([{"kind": "pump", "ts": T0 + 120000, "pump_state": "off"}])
        self.assertEqual(self.flow(d, 120, 160, 0.0), [])
        leak = self.flow(d, 160, 260, 1.2)  # bơm tắt mà vẫn có nước chảy
        self.assertEqual([(e["rule"], e["transition"], e["severity"]) for e in leak], [("leak", "opened", "warning")])
        self.assertEqual([(e["rule"], e["transition"]) for e in self.flow(d, 260, 360, 0.0)], [("leak", "resolved")])

    def test_pump_state_is_taken_at_event_time(self):
        d = device("water_flow")
        # Bơm bật lúc 100 s; lưu lượng tăng từ 100 s. Không được coi là rò rỉ khi chưa biết bơm bật.
        d.process([{"kind": "pump", "ts": T0, "pump_state": "off"}, {"kind": "pump", "ts": T0 + 100000, "pump_state": "on"}])
        out = self.flow(d, 0, 100, 0.0) + self.flow(d, 100, 220, 8.0)
        self.assertEqual(out, [])

    def test_alert_events_match_contract_schema(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema chưa cài")
        schema = json.loads((ROOT / "packages/contracts/schemas/alert.v1.schema.json").read_text())
        d = device()
        events = d.process([reading(T0 + i * 5000, 41, "critical") for i in range(3)])
        events += d.process([reading(T0 + i * 5000, 25) for i in range(3, 6)])
        events += device("water_level").process([reading(T0, 101, quality="invalid", error_reason="out_of_range")])
        silent = device()
        silent.process([reading(T0, 25)])
        events += silent.on_timeout()
        self.assertEqual(len(events), 4)
        for event in events:
            errors = [e.message for e in jsonschema.Draft202012Validator(schema).iter_errors(event)]
            self.assertEqual(errors, [], event)


if __name__ == "__main__":
    unittest.main()
