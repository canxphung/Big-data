"""Replay Intel Berkeley Lab (`greenhouse_sim/intel_lab.py`): đọc dòng gốc, sắp thời gian, ánh xạ zone, bản tin
sensor_event.v1, đồng hồ replay. Không cần broker, không cần file thật (dòng mẫu chép từ data.txt).
"""
import gzip
import io
import json
import pathlib
import re
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "simulator"))
sys.path.insert(0, str(ROOT / "bigdata" / "ingestion"))

from greenhouse_sim import intel_lab as il  # noqa: E402
from greenhouse_sim.catalog import load_catalog  # noqa: E402

try:
    import jsonschema
except ImportError:  # chạy được không cần jsonschema; khi đó bỏ bước kiểm schema
    jsonschema = None

CATALOG = load_catalog(ROOT / "packages" / "contracts" / "sensor_catalog.json")
SCHEMA = json.loads((ROOT / "packages/contracts/schemas/sensor_event.v1.schema.json").read_text(encoding="utf-8"))
DEVICE_ID = re.compile(SCHEMA["properties"]["device_id"]["pattern"])

# Dòng thật của data.txt: mote 1 xếp theo epoch nhưng epoch đếm lại từ đầu, nên timestamp nhảy ±30 ngày; bản 122.153
# °C / -3.91901 % là lúc mote yếu pin. Cuối file có dòng rác (mote 65407) và dòng thiếu cột.
SAMPLE = """\
2004-03-31 03:38:15.757551 2 1 122.153 -3.91901 11.04 2.03397
2004-02-28 00:59:16.02785 3 1 19.9884 37.0933 45.08 2.69964
2004-02-28 01:03:16.33393 11 1 19.3024 38.4629 45.08 2.68742
2004-02-28 00:59:46.5 3 2 19.3 38.4 121.44
2004-02-28 01:00:16 4 2 19.31
2004-03-05 08:29:04.505813 18182 65407 294.251   0.0130561
2004-02-28 00:58:15.315133 1
2004-02-28 01:01:16.1 5 3 nan 37.5 40.0 2.6
"""


def readings(text=SAMPLE, motes=None, start=None, end=None):
    return il.load_readings(io.StringIO(text), motes, CATALOG, start, end)


class ParseTest(unittest.TestCase):
    def test_timestamp_with_short_fraction_and_without_fraction(self):
        base = il.parse_timestamp("2004-02-28", "00:59:16")
        self.assertAlmostEqual(il.parse_timestamp("2004-02-28", "00:59:16.02785") - base, 0.02785, places=6)
        self.assertEqual(il.lab_iso(base), "2004-02-28T00:59:16")
        for bad in (("2004/02/28", "00:59:16"), ("2004-02-28", "0:59:16"), ("2004-02-28", "00:59:16.x")):
            with self.assertRaises(ValueError):
                il.parse_timestamp(*bad)

    def test_full_and_partial_lines(self):
        full, reason = il.parse_line("2004-02-28 00:59:16.02785 3 1 19.9884 37.0933 45.08 2.69964")
        self.assertIsNone(reason)
        self.assertEqual((full.mote, full.epoch), (1, 3))
        self.assertEqual(full.values, (("temperature", 19.9884), ("humidity", 37.0933), ("light", 45.08)))
        temp_only, _ = il.parse_line("2004-02-28 01:00:16 4 2 19.31")
        self.assertEqual(temp_only.values, (("temperature", 19.31),))

    def test_rejected_lines(self):
        self.assertEqual(il.parse_line("2004-02-28 00:58:15.315133 1")[1], "thiếu cột")
        self.assertEqual(il.parse_line("2004-03-05 08:29:04.505813 18182 65407 294.251 0.01")[1], "mote ngoài 1-54")
        self.assertEqual(il.parse_line("2004-02-30x 00:59:16 3 1 19.9")[1], "không đọc được")


class LoadTest(unittest.TestCase):
    def test_sorted_by_time_across_epoch_reset(self):
        rows, stats = readings()
        self.assertEqual([r.t for r in rows], sorted(r.t for r in rows))
        self.assertEqual((rows[0].mote, rows[0].epoch), (1, 3))       # 28/2 trước, dù trong file đứng sau
        self.assertEqual(rows[-1].temperature, 122.153)                # bản 31/3 xuống cuối
        self.assertEqual(stats.skipped, {"thiếu cột": 1, "mote ngoài 1-54": 1})
        self.assertEqual(stats.lines, 8)
        self.assertEqual(stats.kept, 6)

    def test_out_of_range_values_are_kept_raw_and_counted(self):
        rows, stats = readings()
        self.assertEqual(stats.out_of_range, {"temperature": 1, "humidity": 1})
        sick = [r for r in rows if r.temperature == 122.153][0]
        self.assertEqual(sick.humidity, -3.91901)

    def test_non_finite_values_are_dropped_not_sent(self):
        rows, stats = readings()
        self.assertEqual(stats.dropped_values, {"temperature": 1})
        mote3 = [r for r in rows if r.mote == 3][0]
        self.assertEqual(mote3.values, (("humidity", 37.5), ("light", 40.0)))

    def test_mote_filter_and_time_window(self):
        rows, _ = readings(motes=[2])
        self.assertEqual({r.mote for r in rows}, {2})
        rows, _ = readings(start=il.parse_lab_time("2004-02-28T01:00"), end=il.parse_lab_time("2004-03-01"))
        self.assertEqual([(r.mote, r.epoch) for r in rows], [(2, 4), (3, 5), (1, 11)])

    def test_line_without_any_finite_value_is_skipped(self):
        _, stats = readings("2004-02-28 01:01:16.1 5 3 nan nan nan 2.6\n")
        self.assertEqual(stats.skipped, {"không có giá trị": 1})


class MappingTest(unittest.TestCase):
    def test_default_motes_fill_three_greenhouses_of_four_zones(self):
        slots = il.zone_slots(il.DEFAULT_MOTES, 11, 4)
        self.assertEqual(slots[31].node, "gh11/z1")
        self.assertEqual(slots[26].node, "gh11/z4")
        self.assertEqual(slots[45].node, "gh13/z4")
        self.assertEqual(len({s.node for s in slots.values()}), 12)

    def test_invalid_mapping(self):
        with self.assertRaises(ValueError):
            il.zone_slots((1, 1), 11, 4)
        with self.assertRaises(ValueError):
            il.zone_slots(tuple(range(1, 55)), 90, 4)  # cần tới gh103

    def test_parse_motes(self):
        self.assertEqual(il.parse_motes(""), il.DEFAULT_MOTES)
        self.assertEqual(il.parse_motes("all"), tuple(range(1, 55)))
        self.assertEqual(il.parse_motes("7, 45"), (7, 45))
        for bad in ("0", "55", "x"):
            with self.assertRaises(ValueError):
                il.parse_motes(bad)


class EventTest(unittest.TestCase):
    def setUp(self):
        self.rows, _ = readings()
        self.builder = il.EventBuilder(CATALOG, il.zone_slots((1, 2, 3), 11, 4), "replay-intel-lab-test")
        self.at = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)

    def payloads(self, reading):
        return [(out.topic, out.json()) for out in self.builder.build(reading, self.at)]

    def test_payload_follows_sensor_event_v1(self):
        topic, payload = self.payloads(self.rows[0])[0]
        self.assertEqual(topic, "greenhouse/gh11/z1/sensor/temperature")
        self.assertRegex(payload["device_id"], DEVICE_ID)
        self.assertEqual((payload["source"], payload["dataset_id"], payload["unit"]), ("replay", "intel-lab-2004", "°C"))
        self.assertEqual(payload["event_time"], "2026-12-10T08:00:00.000Z")
        if jsonschema is not None:
            validator = jsonschema.Draft202012Validator(SCHEMA)
            for reading in self.rows:
                for _, p in self.payloads(reading):
                    self.assertEqual([e.message for e in validator.iter_errors(p)], [])

    def test_raw_value_is_sent_unchanged(self):
        sick = [r for r in self.rows if r.temperature == 122.153][0]
        values = {p["sensor_type"]: p["value"] for _, p in self.payloads(sick)}
        self.assertEqual(values, {"temperature": 122.153, "humidity": -3.91901, "light": 11.04})

    def test_seq_counts_per_device_and_message_id_is_stable(self):
        mote1 = [r for r in self.rows if r.mote == 1]
        seqs = [p["seq"] for r in mote1 for _, p in self.payloads(r) if p["sensor_type"] == "temperature"]
        self.assertEqual(seqs, [0, 1, 2])
        again = il.EventBuilder(CATALOG, self.builder.slots, "replay-intel-lab-test")
        self.assertEqual(again.message_id(mote1[0], "temperature"), self.builder.message_id(mote1[0], "temperature"))
        other_boot = il.EventBuilder(CATALOG, self.builder.slots, "replay-intel-lab-other")
        self.assertNotEqual(other_boot.message_id(mote1[0], "temperature"),
                            self.builder.message_id(mote1[0], "temperature"))
        ids = {p["message_id"] for r in self.rows for _, p in self.payloads(r)}
        self.assertEqual(len(ids), sum(len(r.values) for r in self.rows))

    def test_identical_source_lines_share_message_id(self):
        line = "2004-02-28 00:59:16.02785 3 1 19.9884 37.0933 45.08 2.69964\n"
        rows, _ = readings(line * 2)
        self.assertEqual(self.builder.message_id(rows[0], "light"), self.builder.message_id(rows[1], "light"))

    def test_nodes_have_status_but_no_command_topic(self):
        nodes = {n.key: n for n in self.builder.nodes()}
        self.assertEqual(nodes["gh11/z1"].status_topic, "greenhouse/gh11/z1/status")
        self.assertTrue(all(n.command_topic is None for n in nodes.values()))

    def test_bridge_keys_by_device_id(self):
        from mqtt_bridge.envelope import build_envelope

        out = self.builder.build(self.rows[0], self.at)[0]
        env = build_envelope(out.topic, out.payload, qos=1, retain=False, dup=False, ingest_time=self.at,
                             ingest_channel="mqtt", bridge_id="test", greenhouse_scope_key="_greenhouse",
                             max_payload_bytes=65536)
        self.assertEqual(env.key, b"gh11-z1-temperature")


class FakeClock:
    def __init__(self, start):
        self.now = start
        self.waits = []

    def wait(self, seconds):
        self.waits.append(round(seconds, 6))
        self.now += timedelta(seconds=seconds)


class FakePublisher:
    def __init__(self):
        self.sent, self.published, self.dropped = [], 0, 0

    def publish(self, out):
        self.sent.append(out.json())
        self.published += 1


class ReplayLoopTest(unittest.TestCase):
    T0 = il.parse_timestamp("2004-02-28", "00:00:00")

    def run_replay(self, offsets, clock, **kwargs):
        rows = [il.Reading(self.T0 + s, 1, i, 20.0, None, None) for i, s in enumerate(offsets)]
        builder = il.EventBuilder(CATALOG, il.zone_slots((1,), 11, 4), "replay-intel-lab-test")
        publisher = FakePublisher()
        replay_clock = il.ReplayClock(self.T0, clock.now, kwargs.pop("speed", 31.0))
        counts = il.replay(rows, builder, publisher, replay_clock, threading.Event(), now=lambda: clock.now,
                           wait=clock.wait, **kwargs)
        return counts, [p["event_time"] for p in publisher.sent]

    def test_event_time_follows_linear_mapping(self):
        start = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
        clock = FakeClock(start)
        counts, times = self.run_replay([0, 31, 62], clock)
        self.assertEqual(times, ["2026-12-10T08:00:00.000Z", "2026-12-10T08:00:01.000Z", "2026-12-10T08:00:02.000Z"])
        self.assertEqual(clock.waits, [1.0, 1.0])
        self.assertEqual(counts, {"events": 3, "readings": 3, "rebases": 0})

    def test_falling_behind_rebases_instead_of_flushing_late_events(self):
        start = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)

        class Sleepy(FakeClock):
            def wait(self, seconds):
                super().wait(seconds)
                if len(self.waits) == 1:
                    self.now += timedelta(seconds=100)  # máy ngủ 100 s trong lần chờ đầu

        clock = Sleepy(start)
        counts, times = self.run_replay([0, 31, 62, 93], clock, max_lag_s=30)
        self.assertEqual(counts["rebases"], 1)
        # bản thứ 3 lẽ ra lúc 08:00:02 nhưng đã 08:01:41: dời mốc về hiện tại, bản sau cách đúng 1 s
        self.assertEqual(times[2:], ["2026-12-10T08:01:41.000Z", "2026-12-10T08:01:42.000Z"])

    def test_duration_stops_the_replay(self):
        clock = FakeClock(datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc))
        counts, _ = self.run_replay([0, 31, 62, 93, 124], clock, duration_s=2.5)
        self.assertEqual(counts["readings"], 3)

    def test_speed_must_be_positive(self):
        with self.assertRaises(ValueError):
            il.ReplayClock(0.0, datetime.now(timezone.utc), 0)


class CliTest(unittest.TestCase):
    def test_dry_run_on_a_gzip_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "data.txt.gz"
            with gzip.open(path, "wt", encoding="ascii") as handle:
                handle.write(SAMPLE)
            out = io.StringIO()
            with redirect_stdout(out):
                code = il.main(["--file", str(path), "--dry-run", "--speed", "1e9", "--motes", "1,2,3"])
        self.assertEqual(code, 0)
        lines = [line.split("\t") for line in out.getvalue().splitlines()]
        # 6 dòng giữ lại: mote 1 ×3 (3 giá trị mỗi dòng), mote 2 (3, rồi chỉ nhiệt độ), mote 3 (nan bị bỏ còn 2)
        self.assertEqual(len(lines), 3 * 3 + 3 + 1 + 2)
        self.assertTrue(all(topic.startswith("greenhouse/gh11/") for topic, _ in lines))

    def test_missing_file(self):
        self.assertEqual(il.main(["--file", "/khong/co/data.txt.gz", "--dry-run"]), 2)


if __name__ == "__main__":
    unittest.main()
