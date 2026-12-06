"""Backfill (ADR-0011), phần không cần Kafka hay Spark: khoảng thời gian theo ngày địa phương, tái lập theo spec, số
dòng silver kỳ vọng (so với cách đếm vét cạn), đóng lượt (không còn bản tin giữ lại hay lỗi chưa có `end`), và bộ ghi
Kafka với producer giả (định tuyến topic, envelope, manifest ghi sau cùng, lỗi giao thì không có manifest)."""
import hashlib
import json
import pathlib
import sys
import unittest
from collections import Counter
from datetime import date, datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "simulator"))
sys.path.insert(0, str(ROOT / "bigdata" / "ingestion"))

from greenhouse_sim import backfill as gen  # noqa: E402
from greenhouse_sim.catalog import load_catalog  # noqa: E402
from greenhouse_sim.faults import FaultConfig  # noqa: E402
from mqtt_bridge import backfill as writer  # noqa: E402
from mqtt_bridge.envelope import decode_payload  # noqa: E402

CATALOG = load_catalog(ROOT / "packages" / "contracts" / "sensor_catalog.json")
HIGH = FaultConfig(random_enabled=True, commands_enabled=False, spike_rate=0.02, duplicate_rate=0.02,
                   late_rate=0.02, malformed_rate=0.02, stuck_per_day=12, dropout_per_day=12)


def spec(run_id="bf-test", days=1, greenhouses=1, zones=1, faults=HIGH, seed=7):
    return gen.BackfillSpec(run_id=run_id, start_day=date(2026, 11, 16), days=days, greenhouses=greenhouses,
                            zones_per_greenhouse=zones, seed=seed, faults=faults)


def run(s):
    sim = gen.build_simulation(s, CATALOG)
    _, end = s.window(CATALOG)
    return sim, [out for _, outs in gen.generate(sim, end, s.chunk_s) for out in outs]


class SpecTest(unittest.TestCase):
    def test_window_is_local_days(self):
        start, end = spec(days=2).window(CATALOG)
        self.assertEqual(start, datetime(2026, 11, 15, 17, 0, tzinfo=timezone.utc))
        self.assertEqual(end, datetime(2026, 11, 17, 17, 0, tzinfo=timezone.utc))

    def test_run_id_and_topics(self):
        self.assertEqual(gen.topics("bf-14d")["sensor"], "backfill.bf-14d.sensor.raw")
        for bad in ("", "BF", "bf_1", "-bf", "bf.1", "x" * 41):
            with self.assertRaises(ValueError):
                gen.validate_run_id(bad)
        with self.assertRaises(ValueError):
            spec(days=0)


class GenerationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = spec()
        cls.sim, cls.outs = run(cls.spec)

    def test_same_spec_same_messages(self):
        _, again = run(self.spec)
        digest = lambda outs: hashlib.sha256(b"".join(o.topic.encode() + o.payload for o in outs)).hexdigest()  # noqa
        self.assertEqual(digest(self.outs), digest(again))
        _, other = run(spec(seed=8))
        self.assertNotEqual(digest(self.outs), digest(other))

    def test_identity_and_no_remote_control(self):
        sensor = [json.loads(o.payload) for o in self.outs
                  if gen.kind_of(o) == "sensor" and o.payload.endswith(b"}")][:200]   # bỏ bản JSON bị cắt
        self.assertTrue(all(p["dataset_id"] == "backfill-bf-test" and p["boot_id"] == "backfill-bf-test"
                            for p in sensor))
        self.assertFalse(any(p.remote for p in self.sim.pumps.values()))
        self.assertFalse(any(node.command_topic for node in self.sim.nodes.values()))
        labels = [json.loads(o.payload) for o in self.outs if gen.kind_of(o) == "ground_truth"]
        self.assertEqual({l["run_id"] for l in labels}, {"bf-test"})
        self.assertEqual({l["trigger"] for l in labels}, {"random"})

    def test_events_stay_inside_the_window(self):
        start, end = self.spec.window(CATALOG)
        times = [json.loads(o.payload)["event_time"] for o in self.outs
                 if gen.kind_of(o) == "sensor" and o.payload.endswith(b"}")]
        iso = lambda t: t.isoformat(timespec="milliseconds").replace("+00:00", "Z")  # noqa: E731
        self.assertGreaterEqual(min(times), iso(start))
        self.assertLess(max(times), iso(end))                   # bản đo lúc end thuộc ngày sau

    def test_close_leaves_nothing_pending(self):
        self.assertEqual(self.sim.faults._pending, [])
        self.assertEqual(self.sim.faults.episodes, {})
        labels = [json.loads(o.payload) for o in self.outs if gen.kind_of(o) == "ground_truth"]
        starts = {l["fault_id"] for l in labels if l["phase"] == "start"}
        ends = {l["fault_id"] for l in labels if l["phase"] == "end"}
        self.assertTrue(starts)
        self.assertEqual(starts, ends)
        sent = Counter(json.loads(o.payload).get("message_id") for o in self.outs if gen.kind_of(o) == "sensor"
                       and o.payload.endswith(b"}"))
        late = [l["message_ids"][0] for l in labels if l["fault"] == "late"]
        self.assertTrue(late)
        self.assertTrue(all(sent[m] == 1 for m in late))   # mọi bản tin trễ đều đã gửi, đúng một lần

    def test_expected_silver_matches_brute_force(self):
        tally = gen.BackfillTally()
        for _, outs in gen.generate(*self._fresh()):
            tally.add(outs)
        sensors = {s.sensor_type: s for s in CATALOG.sensors.values()}
        unique_by_date, invalid = {}, Counter()
        for o in self.outs:
            if gen.kind_of(o) != "sensor":
                continue
            try:
                p = json.loads(o.payload)
            except ValueError:
                invalid["invalid_json"] += 1
                continue
            sensor = sensors[p["sensor_type"]]
            if "value" not in p:
                invalid["invalid_schema"] += 1
            elif p["unit"] != sensor.unit:
                invalid["unit_mismatch"] += 1
            elif not sensor.valid_min <= p["value"] <= sensor.valid_max:
                invalid["out_of_range"] += 1
            else:
                unique_by_date.setdefault(p["event_time"][:10], set()).add(p["message_id"])
        self.assertEqual(tally.expected_silver_by_date(), {d: len(ids) for d, ids in sorted(unique_by_date.items())})
        self.assertEqual(len(tally.expected_silver_by_date()), 2)          # ngày địa phương phủ hai ngày UTC
        self.assertEqual(dict(tally.invalid_expected), dict(invalid))
        summary = tally.summary()
        self.assertEqual(summary["invalid_records_seen"], sum(invalid.values()))
        self.assertGreater(summary["duplicate_copies"], 0)
        self.assertEqual(summary["sensor_records"], sum(1 for o in self.outs if gen.kind_of(o) == "sensor"))

    def _fresh(self):
        sim = gen.build_simulation(self.spec, CATALOG)
        return sim, self.spec.window(CATALOG)[1], self.spec.chunk_s


class FakeMessage:
    def __init__(self, topic, partition, offset):
        self._t, self._p, self._o = topic, partition, offset

    def topic(self):
        return self._t

    def partition(self):
        return self._p

    def offset(self):
        return self._o


class FakeProducer:
    """Producer giả: mỗi topic 3 partition theo key, giao ngay ở poll/flush, có thể từ chối một topic."""

    def __init__(self, fail_topic=None):
        self.records, self._pending, self.offsets, self.fail_topic = [], [], Counter(), fail_topic

    def produce(self, topic, key, value, on_delivery):
        self._pending.append((topic, key, value, on_delivery))

    def poll(self, timeout=0):
        pending, self._pending = self._pending, []
        for topic, key, value, cb in pending:
            if topic == self.fail_topic:
                cb("broker từ chối", FakeMessage(topic, 0, -1))
                continue
            partition = int(hashlib.md5(key).hexdigest(), 16) % (3 if topic.endswith(".sensor.raw") else 1)
            offset = self.offsets[(topic, partition)]
            self.offsets[(topic, partition)] += 1
            self.records.append((topic, partition, offset, key, value))
            cb(None, FakeMessage(topic, partition, offset))
        return len(pending)

    def flush(self, timeout=None):
        self.poll()
        return 0


class WriterTest(unittest.TestCase):
    def test_routes_topics_and_writes_manifest_last(self):
        s = spec(zones=1, faults=FaultConfig(random_enabled=True, commands_enabled=False, malformed_rate=0.01,
                                             duplicate_rate=0.01))
        producer = FakeProducer()
        manifest = writer.write_run(s, CATALOG, producer)
        names = gen.topics(s.run_id)
        topics = Counter(r[0] for r in producer.records)
        self.assertEqual(producer.records[-1][0], names["manifest"])
        self.assertEqual(topics[names["manifest"]], 1)
        self.assertEqual(topics[names["sensor"]], manifest["counts"]["sensor_records"])
        self.assertEqual(topics[names["ground_truth"]], manifest["counts"]["ground_truth_records"])
        self.assertEqual(set(topics), set(names.values()))                  # không ghi trạng thái bơm hay iot.*
        stored = json.loads(producer.records[-1][4])
        self.assertEqual(stored["run_id"], "bf-test")
        self.assertEqual(stored["dataset_id"], "backfill-bf-test")
        self.assertEqual(stored["start"], "2026-11-15T17:00:00.000Z")
        parts = stored["kafka"]["sensor"]["partitions"]
        self.assertEqual(sum(p["records"] for p in parts.values()), manifest["counts"]["sensor_records"])
        self.assertTrue(all(p["last_offset"] == p["records"] - 1 for p in parts.values()))
        env = json.loads(next(r[4] for r in producer.records if r[0] == names["sensor"]))
        self.assertEqual((env["ingest_channel"], env["bridge_id"]), ("backfill", "backfill-bf-test"))
        self.assertIn(b'"dataset_id":"backfill-bf-test"', decode_payload(env))
        self.assertGreater(manifest["counts"]["skipped"].get("actuator", 0), 0)

    def test_delivery_error_means_no_manifest(self):
        s = spec(zones=1, faults=FaultConfig(random_enabled=False, commands_enabled=False))
        producer = FakeProducer(fail_topic=gen.topics(s.run_id)["sensor"])
        with self.assertRaises(RuntimeError):
            writer.write_run(s, CATALOG, producer)
        self.assertFalse(any(r[0].endswith(".manifest") for r in producer.records))


if __name__ == "__main__":
    unittest.main()
