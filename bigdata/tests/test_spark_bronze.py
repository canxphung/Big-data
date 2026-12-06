"""Q1 bronze: mỗi Kafka record ra đúng một dòng, đúng schema của packages/contracts/lake.json, partition xác định.

Cần pyspark; không có thì bỏ qua. Chạy trong image Spark:
    docker run --rm -v "$PWD":/repo:ro -w /repo da_cnpm_242-spark:local \
        python3 -m unittest discover -s bigdata/tests -p 'test_spark*.py' -v
Kafka value được tạo bằng build_envelope của bridge, như dữ liệu thật.
"""
import json
import pathlib
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))
sys.path.insert(0, str(ROOT / "bigdata" / "ingestion"))

try:
    from pyspark.sql import SparkSession
except ImportError:
    SparkSession = None

from mqtt_bridge.envelope import build_envelope  # noqa: E402

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
LAKE = json.loads((ROOT / "packages/contracts/lake.json").read_text(encoding="utf-8"))
BRONZE = LAKE["datasets"]["bronze/sensor_readings"]
TZ = CATALOG["topology"]["timezone"]
TOPIC = "greenhouse/gh01/z1/sensor/temperature"
# Nhận lúc 00:00:30 UTC ngày 06/12: ngày nhận khác ngày của bản trễ (05/12).
INGEST = datetime(2026, 12, 6, 0, 0, 30, tzinfo=timezone.utc)


def event(message_id, **over):
    e = {"schema_version": 1, "message_id": message_id, "device_id": "gh01-z1-temperature", "greenhouse_id": "gh01",
         "zone_id": "z1", "scope": "zone", "sensor_type": "temperature", "value": 25.0, "unit": "°C",
         "event_time": "2026-12-06T00:00:29.000Z", "seq": 1, "boot_id": "b1", "source": "simulator",
         "dataset_id": "live"}
    e.update(over)
    return e


def record(offset, payload, topic=TOPIC, partition=0, ingest=INGEST):
    """(key, value, topic, partition, offset, timestamp, timestampType) như Kafka source của Spark."""
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    env = build_envelope(topic, raw, qos=1, retain=False, dup=False, ingest_time=ingest, ingest_channel="mqtt",
                         bridge_id="test", greenhouse_scope_key="_greenhouse", max_payload_bytes=65536)
    return (env.key, env.value, "iot.sensor.raw", partition, offset, ingest.replace(tzinfo=None), 0)


KAFKA_SCHEMA = ("key binary, value binary, topic string, partition int, offset long, timestamp timestamp, "
                "timestampType int")


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class BronzeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from common.transforms import catalog_frame

        cls.spark = (SparkSession.builder.master("local[1]").appName("q1-test")
                     .config("spark.sql.session.timeZone", "UTC")
                     .config("spark.sql.shuffle.partitions", "1")
                     .config("spark.ui.enabled", "false")
                     .getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")
        cls.catalog = catalog_frame(cls.spark, CATALOG)

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def frame(self, records):
        from common.transforms import BRONZE_COLUMNS, bronze_rows

        kafka = self.spark.createDataFrame(records, KAFKA_SCHEMA)
        return bronze_rows(kafka, self.catalog, TZ).select(*BRONZE_COLUMNS)

    def rows(self, records):
        return {r["kafka_offset"]: r.asDict() for r in self.frame(records).collect()}

    def test_schema_matches_contract(self):
        from common.transforms import BRONZE_COLUMNS, BRONZE_PARTITIONS, UNKNOWN_SENSOR_TYPE

        contract = [(c["name"], c["type"]) for c in BRONZE["columns"]]
        self.assertEqual(tuple(name for name, _ in contract), BRONZE_COLUMNS)
        self.assertEqual(list(BRONZE["partition_by"]), list(BRONZE_PARTITIONS))
        self.assertEqual(BRONZE["unknown_sensor_type"], UNKNOWN_SENSOR_TYPE)
        schema = self.frame([record(0, event("m-1"))]).schema
        self.assertEqual([(f.name, f.dataType.simpleString()) for f in schema], contract)

    def test_valid_record_keeps_provenance_and_raw_bytes(self):
        rec = record(41, event("m-1"), partition=3)
        row = self.rows([rec])[41]
        self.assertEqual((row["kafka_topic"], row["kafka_partition"], row["kafka_key"]),
                         ("iot.sensor.raw", 3, "gh01-z1-temperature"))
        self.assertEqual(bytes(row["raw_value"]), rec[1])
        self.assertEqual((row["quality"], row["status"], row["error_reason"]), ("valid", "normal", None))
        self.assertEqual((row["date"], row["sensor_type"]), (date(2026, 12, 6), "temperature"))
        self.assertEqual(row["event_time"], datetime(2026, 12, 6, 0, 0, 29))
        self.assertEqual((row["ingest_channel"], row["bridge_id"], row["mqtt_topic"]), ("mqtt", "test", TOPIC))
        self.assertEqual((row["source"], row["dataset_id"], row["seq"]), ("simulator", "live", 1))
        self.assertIsNotNone(row["processed_at"])

    def test_every_kind_of_bad_record_is_kept(self):
        records = [
            record(0, b'{"value": 1'),                                   # JSON hỏng
            record(1, b"\xff\xfe"),                                      # không phải UTF-8
            record(2, event("m-2", sensor_type="foo", device_id="gh01-z1-foo"), topic="greenhouse/gh01/z1/sensor/foo"),
            record(3, event("m-3", value=999.0)),                        # ngoài khoảng hợp lệ
            record(4, event("m-4", event_time="2026-12-06T00:05:00.000Z")),  # tương lai so với lúc nhận
            record(5, event("m-5", event_time="2026-12-06T00:00:29")),   # thiếu timezone
            record(6, event("m-6", event_time="2026-12-05T23:50:00.000Z")),  # tới trễ, ngày trước
            record(7, event("m-6", event_time="2026-12-05T23:50:00.000Z")),  # bản trùng ở offset khác
        ]
        garbage = (b"k", b"not an envelope", "iot.sensor.raw", 0, 8, datetime(2026, 12, 4, 23, 0), 0)
        rows = self.rows(records + [garbage])
        self.assertEqual(len(rows), 9)  # không lọc, không loại trùng

        def summary(o):
            r = rows[o]
            return r["quality"], r["error_reason"], str(r["date"]), r["sensor_type"]

        self.assertEqual(summary(0), ("invalid", "invalid_json", "2026-12-06", "_unknown"))
        self.assertEqual(summary(1), ("invalid", "invalid_utf8", "2026-12-06", "_unknown"))
        self.assertEqual(rows[1]["payload_encoding"], "base64")
        self.assertEqual(summary(2), ("invalid", "unknown_sensor_type", "2026-12-06", "_unknown"))
        self.assertEqual(summary(3), ("invalid", "out_of_range", "2026-12-06", "temperature"))
        self.assertEqual(rows[3]["value"], 999.0)
        # Tương lai và thiếu timezone: event_time không dùng được → ngày nhận, event_time null.
        self.assertEqual(summary(4), ("invalid", "future_event", "2026-12-06", "temperature"))
        self.assertIsNone(rows[4]["event_time"])
        self.assertEqual(summary(5), ("invalid", "naive_timestamp", "2026-12-06", "temperature"))
        self.assertIsNone(rows[5]["event_time"])
        # Bản trễ nằm ở ngày của event_time; bản trùng giữ cả hai offset.
        self.assertEqual(summary(6), ("valid", None, "2026-12-05", "temperature"))
        self.assertEqual(summary(7), summary(6))
        self.assertEqual(rows[6]["message_id"], rows[7]["message_id"])
        # Envelope hỏng: giữ nguyên byte, ngày theo Kafka timestamp.
        self.assertEqual(summary(8), ("invalid", "invalid_envelope", "2026-12-04", "_unknown"))
        self.assertEqual(bytes(rows[8]["raw_value"]), b"not an envelope")

    def test_greenhouse_scope_record(self):
        tank = event("m-9", device_id="gh01-water_level", zone_id=None, scope="greenhouse", sensor_type="water_level",
                     value=70.0, unit="%")
        row = self.rows([record(0, tank, topic="greenhouse/gh01/_greenhouse/sensor/water_level")])[0]
        self.assertEqual((row["quality"], row["zone_id"], row["sensor_type"]), ("valid", None, "water_level"))

    def test_partition_is_deterministic_and_round_trips(self):
        records = [record(i, event(f"m-{i}")) for i in range(3)] + [record(3, b"{bad")]
        first = {(r["kafka_offset"], r["date"], r["sensor_type"]) for r in self.frame(records).collect()}
        second = {(r["kafka_offset"], r["date"], r["sensor_type"]) for r in self.frame(records).collect()}
        self.assertEqual(first, second)
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/bronze"
            self.frame(records).write.partitionBy("date", "sensor_type").parquet(path)
            self.assertTrue(pathlib.Path(path, "date=2026-12-06", "sensor_type=_unknown").is_dir())
            back = self.spark.read.parquet(path)
            self.assertEqual(back.count(), 4)
            self.assertEqual(dict((f.name, f.dataType.simpleString()) for f in back.schema)["date"], "date")

    def test_future_is_relative_to_ingest_time(self):
        # INGEST đã ở quá khứ so với giờ chạy test: kết quả chỉ phụ thuộc ingest_time, nên đọc lại lúc nào cũng vậy.
        def at(seconds):
            return (INGEST + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")

        records = [record(0, event("m-a", event_time=at(59))), record(1, event("m-b", event_time=at(61)))]
        rows = self.rows(records)
        self.assertEqual((rows[0]["quality"], rows[0]["date"]), ("valid", date(2026, 12, 6)))
        self.assertIsNotNone(rows[0]["event_time"])
        self.assertEqual((rows[1]["error_reason"], rows[1]["event_time"]), ("future_event", None))
        # Q2–Q5 dùng cùng luật.
        from common.transforms import parse_readings

        values = self.spark.createDataFrame([(r[1],) for r in records], "value binary")
        self.assertEqual([r["error_reason"] for r in parse_readings(values, self.catalog, TZ).collect()],
                         [None, "future_event"])


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class BronzeConfigTest(unittest.TestCase):
    def test_defaults_and_paths(self):
        from streaming.bronze_stream import config_from_env

        cfg = config_from_env(CATALOG, {})
        self.assertEqual(cfg.output_path, "hdfs://namenode:8020/iot/bronze/sensor_readings")
        self.assertEqual(cfg.checkpoint_path, "hdfs://namenode:8020/iot/checkpoints/q1_bronze")
        self.assertEqual(BRONZE["path"].format(lake_uri=LAKE["default_lake_uri"]), cfg.output_path)
        self.assertEqual(BRONZE["checkpoint"].format(lake_uri=LAKE["default_lake_uri"]), cfg.checkpoint_path)
        self.assertEqual((cfg.starting_offsets, cfg.fail_on_data_loss, cfg.trigger_interval, cfg.replication),
                         ("earliest", True, "60 seconds", 1))
        self.assertEqual(cfg.greenhouse_tz, TZ)
        other = config_from_env(CATALOG, {"LAKE_URI": "s3a://bucket/iot/", "Q1_STARTING_OFFSETS": "latest"})
        self.assertEqual(other.output_path, "s3a://bucket/iot/bronze/sensor_readings")
        with self.assertRaises(ValueError):
            config_from_env(CATALOG, {"Q1_STARTING_OFFSETS": "now"})
        with self.assertRaises(ValueError):
            config_from_env(CATALOG, {"LAKE_REPLICATION": "0"})

    def test_progress_line(self):
        from streaming.bronze_stream import progress_line

        line = progress_line({"batchId": 7, "numInputRows": 1000, "durationMs": {"triggerExecution": 1234},
                              "sources": [{"endOffset": {"iot.sensor.raw": {"10": 5, "2": 9}},
                                           "metrics": {"maxOffsetsBehindLatest": "0"}}]})
        self.assertEqual(line, "batch 7: 1000 record, 1234 ms, tới offset 2:9, 10:5, còn sau Kafka 0")


if __name__ == "__main__":
    unittest.main()
