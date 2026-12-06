"""Q6 archive (ADR-0009): ground truth và lịch sử tưới vào bronze, mỗi record một dòng kể cả hỏng, đúng schema của
packages/contracts/lake.json.

Cần pyspark; chạy trong image Spark:
    docker run --rm -v "$PWD":/repo:ro -w /repo da_cnpm_242-spark:local \
        python3 -m unittest discover -s bigdata/tests -p 'test_spark*.py' -v
Ground truth sinh bằng chính simulator, rồi bọc bằng build_envelope của bridge, như dữ liệu thật.
"""
import json
import pathlib
import sys
import unittest
from datetime import date, datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))
sys.path.insert(0, str(ROOT / "bigdata" / "ingestion"))
sys.path.insert(0, str(ROOT / "bigdata" / "simulator"))

try:
    from pyspark.sql import SparkSession
except ImportError:
    SparkSession = None

from greenhouse_sim.catalog import load_catalog  # noqa: E402
from greenhouse_sim.faults import CONTROL_NODE, GROUND_TRUTH_TOPIC, FaultConfig  # noqa: E402
from greenhouse_sim.simulation import Simulation  # noqa: E402
from mqtt_bridge.envelope import build_envelope  # noqa: E402

LAKE = json.loads((ROOT / "packages/contracts/lake.json").read_text(encoding="utf-8"))
INGEST = datetime(2026, 12, 6, 3, 0, 30, tzinfo=timezone.utc)
KAFKA_SCHEMA = ("key binary, value binary, topic string, partition int, offset long, timestamp timestamp, "
                "timestampType int")
KINDS = {"iot.actuator.commands": "command", "iot.actuator.results": "result", "iot.actuator.state": "state"}


def enveloped(topic, mqtt_topic, payload, offset, partition=0):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    env = build_envelope(mqtt_topic, raw, qos=1, retain=False, dup=False, ingest_time=INGEST, ingest_channel="mqtt",
                         bridge_id="test", greenhouse_scope_key="_greenhouse", max_payload_bytes=65536)
    return (env.key, env.value, topic, partition, offset, INGEST.replace(tzinfo=None), 0)


def plain(topic, payload, offset, key=b"gh01-z1"):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return (key, raw, topic, 0, offset, INGEST.replace(tzinfo=None), 0)


def simulated_ground_truth():
    """Ground truth thật của simulator: một spike (instant) và một dropout (start + end)."""
    catalog = load_catalog(ROOT / "packages" / "contracts" / "sensor_catalog.json")
    sim = Simulation(catalog, greenhouses=1, zones_per_greenhouse=2, seed=3, start=INGEST - timedelta(minutes=10),
                     boot_id="boot-a", max_catch_up_s=None, faults=FaultConfig(run_id="run-a"))
    out = []
    send = lambda cmd: out.extend(sim.handle_command(CONTROL_NODE, json.dumps(cmd).encode(), sim.now))  # noqa: E731
    send({"fault": "spike", "greenhouse_id": "gh01", "zone_id": "z1", "sensor_type": "temperature"})
    send({"fault": "dropout", "greenhouse_id": "gh01", "zone_id": "z2", "duration_s": 30})
    end = sim.now + timedelta(seconds=40)
    while sim.now < end:
        out.extend(sim.advance(sim.now + timedelta(seconds=1)))
    return [o.payload for o in out if o.topic == GROUND_TRUTH_TOPIC]


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class ArchiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spark = (SparkSession.builder.master("local[1]").appName("q6-test")
                     .config("spark.sql.session.timeZone", "UTC")
                     .config("spark.sql.shuffle.partitions", "1")
                     .config("spark.ui.enabled", "false")
                     .getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def kafka(self, records):
        return self.spark.createDataFrame(records, KAFKA_SCHEMA)

    def assert_contract(self, df, dataset):
        contract = [(c["name"], c["type"]) for c in LAKE["datasets"][dataset]["columns"]]
        self.assertEqual([(f.name, f.dataType.simpleString()) for f in df.schema], contract)

    def test_ground_truth_keeps_every_record_and_details(self):
        from common.transforms import GROUND_TRUTH_COLUMNS, ground_truth_rows

        payloads = simulated_ground_truth()
        self.assertEqual(len(payloads), 3)
        records = [enveloped("iot.sim.ground_truth", "sim/ground_truth", p, i) for i, p in enumerate(payloads)]
        records += [enveloped("iot.sim.ground_truth", "sim/ground_truth", b'{"fault_id": "x", "fault"', 3),
                    enveloped("iot.sim.ground_truth", "sim/ground_truth",
                              dict(json.loads(payloads[0]), fault="flood"), 4),
                    (b"k", b"not an envelope", "iot.sim.ground_truth", 0, 5, datetime(2026, 12, 5, 23, 0), 0)]
        df = ground_truth_rows(self.kafka(records)).select(*GROUND_TRUTH_COLUMNS)
        self.assert_contract(df, "bronze/ground_truth")
        rows = {r["kafka_offset"]: r.asDict() for r in df.collect()}
        self.assertEqual(len(rows), 6)
        by_phase = {(r["fault"], r["phase"]): r for r in rows.values() if r["quality"] == "valid"}
        self.assertEqual(set(by_phase), {("spike", "instant"), ("dropout", "start"), ("dropout", "end")})
        spike = by_phase[("spike", "instant")]
        original = json.loads(payloads[[json.loads(p)["fault"] for p in payloads].index("spike")])
        self.assertEqual(json.loads(spike["details"]), original["details"])  # object giữ nguyên văn JSON
        self.assertEqual((spike["run_id"], spike["message_ids"], spike["expected"]),
                         ("run-a", original["message_ids"], original["expected"]))
        self.assertEqual(spike["start_time"], spike["end_time"])
        self.assertEqual(by_phase[("dropout", "start")]["fault_id"], by_phase[("dropout", "end")]["fault_id"])
        self.assertIsNone(by_phase[("dropout", "start")]["end_time"])
        self.assertEqual(spike["date"], date(2026, 12, 6))
        # Hỏng vẫn giữ, kèm byte gốc và lý do.
        self.assertEqual((rows[3]["quality"], rows[3]["error_reason"]), ("invalid", "invalid_json"))
        self.assertEqual((rows[4]["quality"], rows[4]["error_reason"]), ("invalid", "invalid_schema"))
        self.assertEqual((rows[5]["error_reason"], bytes(rows[5]["raw_value"]), rows[5]["date"]),
                         ("invalid_envelope", b"not an envelope", date(2026, 12, 5)))

    def test_irrigation_history_from_commands_results_and_states(self):
        from common.transforms import IRRIGATION_COLUMNS, irrigation_rows

        command = {"command_id": "c-1", "greenhouse_id": "gh01", "zone_id": "z1", "action": "on", "duration_s": 600,
                   "issued_at": "2026-12-06T03:00:00Z", "expires_at": "2026-12-06T03:05:00Z", "actor": "user",
                   "correlation_id": "corr-1"}
        state = {"command_id": "c-1", "state": "on", "event_time": "2026-12-06T03:00:01.000Z", "boot_id": "b",
                 "seq": 4}
        result = {"command_id": "c-1", "result": "applied", "reason": None, "event_time": "2026-12-06T03:00:01.000Z",
                  "boot_id": "b", "seq": 3}
        local = {"command_id": None, "state": "off", "event_time": "2026-12-05T23:59:59.000Z", "boot_id": "b", "seq": 9}
        records = [
            plain("iot.actuator.commands", command, 0),
            plain("iot.actuator.commands", {k: v for k, v in command.items() if k != "actor"}, 1),
            enveloped("iot.actuator.results", "greenhouse/gh01/z1/actuator/pump/result", result, 0),
            enveloped("iot.actuator.state", "greenhouse/gh01/z1/actuator/pump/state", state, 0),
            enveloped("iot.actuator.state", "greenhouse/gh02/z3/actuator/pump/state", local, 1, partition=2),
            enveloped("iot.actuator.state", "greenhouse/gh01/z1/actuator/pump/state", dict(state, state="rejected"), 2),
            (b"gh01-z1", b"\xff garbage", "iot.actuator.state", 0, 3, INGEST.replace(tzinfo=None), 0),
        ]
        df = irrigation_rows(self.kafka(records), KINDS).select(*IRRIGATION_COLUMNS)
        self.assert_contract(df, "bronze/irrigation_events")
        rows = {(r["kafka_topic"], r["kafka_partition"], r["kafka_offset"]): r.asDict() for r in df.collect()}
        self.assertEqual(len(rows), 7)
        cmd = rows[("iot.actuator.commands", 0, 0)]
        self.assertEqual((cmd["kind"], cmd["quality"], cmd["greenhouse_id"], cmd["action"], cmd["duration_s"],
                          cmd["envelope_version"]), ("command", "valid", "gh01", "on", 600, None))
        self.assertEqual(cmd["issued_at"], datetime(2026, 12, 6, 3, 0))
        self.assertEqual(rows[("iot.actuator.commands", 0, 1)]["error_reason"], "invalid_schema")
        res = rows[("iot.actuator.results", 0, 0)]
        self.assertEqual((res["kind"], res["quality"], res["zone_id"], res["result"], res["seq"]),
                         ("result", "valid", "z1", "applied", 3))
        st = rows[("iot.actuator.state", 0, 0)]
        self.assertEqual((st["kind"], st["state"], st["command_id"]), ("state", "on", "c-1"))
        # Trạng thái do bộ điều khiển cục bộ: không có command_id, nhà kính/zone lấy từ topic, ngày theo event_time.
        loc = rows[("iot.actuator.state", 2, 1)]
        self.assertEqual((loc["quality"], loc["greenhouse_id"], loc["zone_id"], loc["command_id"], loc["date"]),
                         ("valid", "gh02", "z3", None, date(2026, 12, 5)))
        self.assertEqual(rows[("iot.actuator.state", 0, 2)]["error_reason"], "invalid_schema")
        bad = rows[("iot.actuator.state", 0, 3)]
        self.assertEqual((bad["error_reason"], bytes(bad["raw_value"]), bad["kind"]),
                         ("invalid_envelope", b"\xff garbage", "state"))


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class ArchiveConfigTest(unittest.TestCase):
    def test_paths_match_contract(self):
        from streaming.bronze_stream import config_from_env

        catalog = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
        cfg = config_from_env(catalog, {})
        uri = LAKE["default_lake_uri"]
        for dataset, query in (("bronze/ground_truth", "q6_ground_truth"),
                               ("bronze/irrigation_events", "q6_irrigation_events")):
            spec = LAKE["datasets"][dataset]
            self.assertEqual(cfg.lake_path(dataset), spec["path"].format(lake_uri=uri))
            self.assertEqual(cfg.checkpoint_for(query), spec["checkpoint"].format(lake_uri=uri))
        self.assertEqual((cfg.q6_enabled, cfg.q6_trigger_interval), (True, "5 minutes"))
        self.assertFalse(config_from_env(catalog, {"Q6_ENABLED": "false"}).q6_enabled)

    def test_progress_line_names_topics_when_several(self):
        from streaming.bronze_stream import progress_line

        line = progress_line({"batchId": 2, "numInputRows": 5, "durationMs": {"triggerExecution": 900},
                              "sources": [{"endOffset": {"iot.actuator.state": {"0": 7}, "iot.actuator.results": {"0": 2}},
                                           "metrics": {}}]})
        self.assertEqual(line, "batch 2: 5 record, 900 ms, tới offset iot.actuator.results:0:2, "
                               "iot.actuator.state:0:7, còn sau Kafka -")


if __name__ == "__main__":
    unittest.main()
