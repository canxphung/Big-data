"""Bản tin replay Intel Lab qua bronze (Q1) và parse (Q2–Q5): đúng nguồn gốc, và giá trị mote yếu pin bị đánh
`out_of_range` thay vì lọt vào số liệu.

Cần pyspark; chạy trong image Spark:
    docker run --rm -v "$PWD":/repo:ro -w /repo da_cnpm_242-spark:local \
        python3 -m unittest discover -s bigdata/tests -p 'test_spark*.py' -v
Bản tin dựng bằng chính EventBuilder của replay, Kafka value bằng build_envelope của bridge.
"""
import io
import json
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))
sys.path.insert(0, str(ROOT / "bigdata" / "ingestion"))
sys.path.insert(0, str(ROOT / "bigdata" / "simulator"))

try:
    from pyspark.sql import SparkSession
except ImportError:
    SparkSession = None

from greenhouse_sim import intel_lab as il  # noqa: E402
from greenhouse_sim.catalog import load_catalog  # noqa: E402
from mqtt_bridge.envelope import build_envelope  # noqa: E402

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
SIM_CATALOG = load_catalog(ROOT / "packages/contracts/sensor_catalog.json")
TZ = CATALOG["topology"]["timezone"]
INGEST = datetime(2026, 12, 10, 8, 0, 30, tzinfo=timezone.utc)
KAFKA_SCHEMA = ("key binary, value binary, topic string, partition int, offset long, timestamp timestamp, "
                "timestampType int")
# Hai dòng gốc của mote 1: một bình thường, một lúc yếu pin (nhiệt độ 122 °C, độ ẩm âm; ánh sáng vẫn hợp lệ).
LINES = ("2004-02-28 00:59:16.02785 3 1 19.9884 37.0933 45.08 2.69964\n"
         "2004-03-31 03:38:15.757551 2 1 122.153 -3.91901 11.04 2.03397\n")


def replay_records():
    """Kafka records của hai dòng trên, phát lúc INGEST − 1 s, như bridge đưa vào iot.sensor.raw."""
    readings, _ = il.load_readings(io.StringIO(LINES), None, SIM_CATALOG)
    builder = il.EventBuilder(SIM_CATALOG, il.zone_slots((1,), 11, 4), "replay-intel-lab-test")
    records = []
    for reading in readings:
        for out in builder.build(reading, INGEST - timedelta(seconds=1)):
            env = build_envelope(out.topic, out.payload, qos=1, retain=False, dup=False, ingest_time=INGEST,
                                 ingest_channel="mqtt", bridge_id="test", greenhouse_scope_key="_greenhouse",
                                 max_payload_bytes=65536)
            records.append((env.key, env.value, "iot.sensor.raw", 0, len(records), INGEST.replace(tzinfo=None), 0))
    return records


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class IntelLabThroughSparkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from common.transforms import catalog_frame

        cls.spark = (SparkSession.builder.master("local[1]").appName("intel-lab-test")
                     .config("spark.sql.session.timeZone", "UTC")
                     .config("spark.sql.shuffle.partitions", "1")
                     .config("spark.ui.enabled", "false")
                     .getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")
        cls.catalog = catalog_frame(cls.spark, CATALOG)
        cls.records = replay_records()

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def test_bronze_keeps_replay_provenance(self):
        from common.transforms import BRONZE_COLUMNS, bronze_rows

        kafka = self.spark.createDataFrame(self.records, KAFKA_SCHEMA)
        rows = [r.asDict() for r in bronze_rows(kafka, self.catalog, TZ).select(*BRONZE_COLUMNS).collect()]
        self.assertEqual(len(rows), 6)
        for row in rows:
            self.assertEqual((row["source"], row["dataset_id"], row["greenhouse_id"], row["zone_id"]),
                             ("replay", "intel-lab-2004", "gh11", "z1"))
            self.assertEqual(row["kafka_key"], f"gh11-z1-{row['sensor_type']}")
            self.assertIsNone(row["parse_error"])

    def test_dying_mote_values_are_flagged_out_of_range(self):
        from common.transforms import parse_readings

        df = self.spark.createDataFrame([(r[1].decode(),) for r in self.records], "value string")
        got = {(r["sensor_type"], r["value"]): (r["quality"], r["error_reason"])
               for r in parse_readings(df, self.catalog, TZ).collect()}
        self.assertEqual(got, {
            ("temperature", 19.9884): ("valid", None),
            ("humidity", 37.0933): ("valid", None),
            ("light", 45.08): ("valid", None),
            ("temperature", 122.153): ("invalid", "out_of_range"),
            ("humidity", -3.91901): ("invalid", "out_of_range"),
            ("light", 11.04): ("valid", None),
        })


if __name__ == "__main__":
    unittest.main()
