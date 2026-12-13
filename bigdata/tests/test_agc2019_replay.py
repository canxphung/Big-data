"""Replay Autonomous Greenhouse Challenge 2019 (`greenhouse_sim/agc2019.py`): đọc và ghép hai file CSV của mỗi khoang,
đổi đơn vị, ánh xạ zone, bản tin sensor_event.v1, CLI --dry-run. Không cần broker, không cần bộ dữ liệu thật: CSV mẫu
chép định dạng file gốc (cột thừa, khoảng trắng, NaN). Vòng phát theo đồng hồ dùng chung với Intel Lab, đã test ở
test_intel_lab_replay.py.
"""
import io
import json
import pathlib
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "simulator"))
sys.path.insert(0, str(ROOT / "bigdata" / "ingestion"))

from greenhouse_sim import agc2019 as agc  # noqa: E402
from greenhouse_sim.catalog import load_catalog  # noqa: E402
from greenhouse_sim.intel_lab import lab_iso, zone_slots  # noqa: E402

try:
    import jsonschema
except ImportError:  # chạy được không cần jsonschema; khi đó bỏ bước kiểm schema
    jsonschema = None

CATALOG = load_catalog(ROOT / "packages" / "contracts" / "sensor_catalog.json")
SCHEMA = json.loads((ROOT / "packages/contracts/schemas/sensor_event.v1.schema.json").read_text(encoding="utf-8"))
DEVICE_ID = re.compile(SCHEMA["properties"]["device_id"]["pattern"])

# Định dạng như file gốc. CO2air −499 và Rhair −22,2 là lỗi có thật trong Reference/GreenhouseClimate.csv (ở đây ghép
# vào cùng một dòng). Dòng 00:10 trống hết ở cả hai file.
FILES = {
    "Reference/GreenhouseClimate.csv": """\
%time,AssimLight,CO2air,Cum_irr,Rhair,Tair,Tot_PAR,pH_drain_PC,water_sup
43815.00000,   0,  472,  0.4, 60.6, 20.9,    0, 6.3, 25.0
43815.00347,   0,  501,  0.5, 61.4, 20.7,    0, 6.3, 26.0
43815.00694, NaN,  NaN,  NaN,  NaN,  NaN,  NaN, NaN,  NaN
43815.01042,   0, -499,  0.5,-22.2, 21.2, 1005, 6.2, 26.0
""",
    "Reference/GrodanSens.csv": """\
%time,EC_slab1,EC_slab2,WC_slab1,WC_slab2,t_slab1,t_slab2
43815.00000,  NaN,  NaN,  NaN,  NaN,  NaN,  NaN
43815.00347,  5.1,  5.0, 85.2, 80.1, 18.4, 18.3
43815.00694,  NaN,  NaN,  NaN,  NaN,  NaN,  NaN
43815.01042,  5.2,  5.1, 85.0, 80.0, 18.5, 18.4
""",
    "AICU/GreenhouseClimate.csv": """\
%time,CO2air,Rhair,Tair,Tot_PAR,pH_drain_PC
43815.00000,  410, 70.1, 19.0,   12, 5.9
43815.00347,  415, 70.3, 19.1,   13, 5.9
""",
    # Thiếu dòng 00:00: các cảm biến giá thể của dòng đó không có giá trị.
    "AICU/GrodanSens.csv": """\
%time,EC_slab1,EC_slab2,WC_slab1,WC_slab2,t_slab1,t_slab2
43815.00347,  4.0,  4.1, 70.0, 71.0, 17.0, 17.1
""",
}


def write_dataset(root: pathlib.Path, files=FILES) -> pathlib.Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


class DatasetCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.dir = write_dataset(pathlib.Path(holder.name))

    def load(self, compartments=("Reference", "AICU"), start=None, end=None):
        return agc.load_readings(self.dir, compartments, CATALOG, start, end)


class LoadTest(DatasetCase):
    def test_excel_serial_days_round_to_the_five_minute_grid(self):
        self.assertEqual(lab_iso(agc.excel_to_seconds(43815.0)), "2019-12-16T00:00:00")
        self.assertEqual(lab_iso(agc.excel_to_seconds(43815.00347)), "2019-12-16T00:05:00")
        self.assertEqual(lab_iso(agc.excel_to_seconds(43815.01042)), "2019-12-16T00:15:00")

    def test_climate_and_root_zone_are_joined_by_timestamp(self):
        rows, stats = self.load(("Reference",))
        self.assertEqual([lab_iso(r.t)[11:] for r in rows], ["00:00:00", "00:05:00", "00:15:00"])
        self.assertEqual(stats.skipped, {"không có giá trị": 1})
        first = dict(rows[0].pairs)
        self.assertEqual(first, {"temperature": 20.9, "humidity": 60.6, "co2": 472.0, "light": 0.0, "soil_ph": 6.3})
        self.assertEqual(dict(rows[1].pairs)["soil_moisture"], 85.2)
        self.assertEqual(dict(rows[1].pairs)["soil_ec"], 5.1)
        self.assertEqual(dict(rows[1].pairs)["soil_temperature"], 18.4)
        self.assertEqual(stats.missing_values["soil_moisture"], 2)  # dòng 00:00 và dòng trống

    def test_par_is_converted_to_lux(self):
        rows, _ = self.load(("Reference",))
        self.assertEqual(dict(rows[2].pairs)["light"], 1005 * agc.PAR_TO_LUX)

    def test_out_of_range_values_are_kept_raw_and_counted(self):
        rows, stats = self.load(("Reference",))
        values = dict(rows[2].pairs)
        self.assertEqual((values["co2"], values["humidity"]), (-499.0, -22.2))
        self.assertEqual(stats.out_of_range, {"co2": 1, "humidity": 1})

    def test_missing_root_zone_row_leaves_only_climate_values(self):
        rows, _ = self.load(("AICU",))
        self.assertEqual(set(dict(rows[0].pairs)), {"temperature", "humidity", "co2", "light", "soil_ph"})
        self.assertEqual(len(rows[1].pairs), 8)

    def test_sorted_by_time_then_compartment_order(self):
        rows, stats = self.load(("AICU", "Reference"))
        self.assertEqual([(lab_iso(r.t)[11:16], r.compartment) for r in rows],
                         [("00:00", "AICU"), ("00:00", "Reference"), ("00:05", "AICU"), ("00:05", "Reference"),
                          ("00:15", "Reference")])
        self.assertEqual(stats.per_compartment, {"AICU": 2, "Reference": 3})
        self.assertEqual((stats.first, stats.last), (rows[0].t, rows[-1].t))

    def test_time_window(self):
        start, end = agc.excel_to_seconds(43815.00347), agc.excel_to_seconds(43815.01042)
        rows, _ = self.load(start=start, end=end)
        self.assertEqual({lab_iso(r.t)[11:16] for r in rows}, {"00:05"})

    def test_missing_column_is_an_error(self):
        (self.dir / "AICU/GrodanSens.csv").write_text("%time,EC_slab1\n43815.0, 4.0\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "WC_slab1"):
            self.load(("AICU",))


class MappingTest(unittest.TestCase):
    def test_six_compartments_fill_gh21_then_gh22(self):
        slots = zone_slots(agc.COMPARTMENTS, agc.DEFAULT_GREENHOUSE_START, CATALOG.zones_per_greenhouse)
        self.assertEqual([slots[c].node for c in agc.COMPARTMENTS],
                         ["gh21/z1", "gh21/z2", "gh21/z3", "gh21/z4", "gh22/z1", "gh22/z2"])

    def test_parse_compartments(self):
        self.assertEqual(agc.parse_compartments(""), agc.COMPARTMENTS)
        self.assertEqual(agc.parse_compartments(" aicu, Reference "), ("AICU", "Reference"))
        with self.assertRaisesRegex(ValueError, "khoang"):
            agc.parse_compartments("Reference,Greenhouse9")

    def test_every_mapped_sensor_is_in_the_catalog(self):
        self.assertTrue(set(agc.SENSORS) <= set(CATALOG.sensors))
        self.assertEqual(set(CATALOG.sensors) - set(agc.SENSORS), {"water_level", "water_flow"})


class EventTest(DatasetCase):
    def setUp(self):
        super().setUp()
        self.rows, _ = self.load()
        self.builder = agc.EventBuilder(CATALOG, zone_slots(("Reference", "AICU"), 21, 4), "replay-agc-2019-test")
        self.at = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)

    def payloads(self, reading):
        return [(out.topic, out.json()) for out in self.builder.build(reading, self.at)]

    def test_payload_follows_sensor_event_v1(self):
        reference = [r for r in self.rows if r.compartment == "Reference"]
        topic, payload = self.payloads(reference[0])[0]
        self.assertEqual(topic, "greenhouse/gh21/z1/sensor/temperature")
        self.assertRegex(payload["device_id"], DEVICE_ID)
        self.assertEqual((payload["source"], payload["dataset_id"], payload["unit"]), ("replay", "agc-2019", "°C"))
        self.assertEqual(payload["event_time"], "2026-12-11T08:00:00.000Z")
        units = {p["sensor_type"]: p["unit"] for r in self.rows for _, p in self.payloads(r)}
        self.assertEqual((units["light"], units["soil_ec"], units["co2"]), ("lux", "mS/cm", "ppm"))
        if jsonschema is not None:
            validator = jsonschema.Draft202012Validator(SCHEMA)
            for reading in self.rows:
                for _, p in self.payloads(reading):
                    self.assertEqual([e.message for e in validator.iter_errors(p)], [])

    def test_seq_counts_per_device_and_message_id_is_stable(self):
        reference = [r for r in self.rows if r.compartment == "Reference"]
        sent = [p for r in reference for _, p in self.payloads(r)]
        self.assertEqual([p["seq"] for p in sent if p["sensor_type"] == "temperature"], [0, 1, 2])
        # dòng 00:00 không có giá trị giá thể: không tốn seq
        self.assertEqual([p["seq"] for p in sent if p["sensor_type"] == "soil_moisture"], [0, 1])
        again = agc.EventBuilder(CATALOG, self.builder.slots, "replay-agc-2019-test")
        self.assertEqual(again.message_id(reference[0], "co2"), self.builder.message_id(reference[0], "co2"))
        other = agc.EventBuilder(CATALOG, self.builder.slots, "replay-agc-2019-other")
        self.assertNotEqual(other.message_id(reference[0], "co2"), self.builder.message_id(reference[0], "co2"))
        ids = {p["message_id"] for r in self.rows for _, p in self.payloads(r)}
        self.assertEqual(len(ids), sum(len(r.pairs) for r in self.rows))

    def test_nodes_have_status_but_no_command_topic(self):
        nodes = {n.key: n for n in self.builder.nodes()}
        self.assertEqual(set(nodes), {"gh21/z1", "gh21/z2"})
        self.assertTrue(all(n.command_topic is None for n in nodes.values()))

    def test_bridge_keys_by_device_id(self):
        from mqtt_bridge.envelope import build_envelope

        out = self.builder.build(self.rows[0], self.at)[0]
        env = build_envelope(out.topic, out.payload, qos=1, retain=False, dup=False, ingest_time=self.at,
                             ingest_channel="mqtt", bridge_id="test", greenhouse_scope_key="_greenhouse",
                             max_payload_bytes=65536)
        self.assertEqual(env.key, b"gh21-z1-temperature")


class CliTest(DatasetCase):
    def test_dry_run(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = agc.main(["--dir", str(self.dir), "--dry-run", "--speed", "1e9", "--compartments", "reference,aicu"])
        self.assertEqual(code, 0)
        lines = [line.split("\t") for line in out.getvalue().splitlines()]
        # Reference: 5 + 8 + 8 giá trị; AICU: 5 + 8
        self.assertEqual(len(lines), 21 + 13)
        topics = {topic.rsplit("/sensor/", 1)[0] for topic, _ in lines}
        self.assertEqual(topics, {"greenhouse/gh21/z1", "greenhouse/gh21/z2"})

    def test_missing_dataset(self):
        self.assertEqual(agc.main(["--dir", str(self.dir / "khong-co"), "--dry-run"]), 2)
        self.assertEqual(agc.main(["--dir", str(self.dir), "--dry-run"]), 2)  # thiếu 4 khoang còn lại


if __name__ == "__main__":
    unittest.main()
