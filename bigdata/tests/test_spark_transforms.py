"""Transform Spark của Q5: kiểm tra theo catalog, status, chuẩn hóa thời gian, chọn bản mới nhất.

Cần pyspark; không có thì bỏ qua. Chạy trong image Spark (đã có pyspark):
    docker run --rm -v "$PWD":/repo:ro -w /repo da_cnpm_242-spark:local \
        python3 -m unittest discover -s bigdata/tests -p 'test_spark*.py' -v
Kafka value được tạo bằng chính build_envelope của bridge, như dữ liệu thật.
"""
import itertools
import json
import pathlib
import sys
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))
sys.path.insert(0, str(ROOT / "bigdata" / "ingestion"))

try:
    from pyspark.sql import SparkSession
except ImportError:  # máy chỉ có Python thường
    SparkSession = None

from mqtt_bridge.envelope import build_envelope  # noqa: E402

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
FIXTURES = json.loads((ROOT / "packages/contracts/fixtures/sensor_events.json").read_text(encoding="utf-8"))
TZ = CATALOG["topology"]["timezone"]
_ids = itertools.count(1)


def event(**over):
    e = {"schema_version": 1, "message_id": f"m-{next(_ids)}", "device_id": "gh01-z1-temperature",
         "greenhouse_id": "gh01", "zone_id": "z1", "scope": "zone", "sensor_type": "temperature", "value": 25.0,
         "unit": "°C", "event_time": "2026-11-05T01:00:00.000Z", "seq": 1, "boot_id": "b1", "source": "simulator"}
    e.update(over)
    return {k: v for k, v in e.items() if v is not ...}  # `...` = bỏ hẳn field


def kafka_value(payload, topic="greenhouse/gh01/z1/sensor/temperature") -> str:
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    env = build_envelope(topic, raw, qos=1, retain=False, dup=False, ingest_time=datetime.now(timezone.utc),
                         ingest_channel="mqtt", bridge_id="test", greenhouse_scope_key="_greenhouse",
                         max_payload_bytes=65536)
    return env.value.decode()


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class SparkTransformTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from common.transforms import catalog_frame

        cls.spark = (SparkSession.builder.master("local[1]").appName("q5-test")
                     .config("spark.sql.session.timeZone", "UTC")
                     .config("spark.sql.shuffle.partitions", "1")
                     .config("spark.ui.enabled", "false")
                     .getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")
        cls.catalog = catalog_frame(cls.spark, CATALOG)

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def parse(self, values):
        from common.transforms import parse_readings

        df = self.spark.createDataFrame([(v,) for v in values], "value string")
        return [r.asDict() for r in parse_readings(df, self.catalog, TZ).collect()]

    def one(self, payload, topic="greenhouse/gh01/z1/sensor/temperature"):
        return self.parse([kafka_value(payload, topic)])[0]

    def test_contract_fixtures(self):
        expected = {"valid_zone": None, "valid_water_level_greenhouse_scope": None, "duplicate_of_m-0001": None,
                    "out_of_range_value": "out_of_range", "missing_message_id": "invalid_schema",
                    "greenhouse_scope_with_zone": "scope_mismatch", "naive_timestamp": "naive_timestamp",
                    "unknown_sensor_type": "unknown_sensor_type"}
        self.assertEqual(set(expected), {f["id"] for f in FIXTURES})
        rows = self.parse([kafka_value(f["event"]) for f in FIXTURES])
        for fixture, row in zip(FIXTURES, rows):
            self.assertEqual(row["error_reason"], expected[fixture["id"]], fixture["id"])
            self.assertEqual(row["quality"], "valid" if expected[fixture["id"]] is None else "invalid")
        tank = rows[1]
        self.assertEqual((tank["scope"], tank["zone_id"], tank["status"]), ("greenhouse", None, "normal"))

    def test_envelope_level_errors(self):
        self.assertEqual(self.one(b'{"value": 1')["error_reason"], "invalid_json")
        self.assertEqual(self.one(b"\xff\xfe")["error_reason"], "invalid_utf8")
        self.assertEqual(self.parse(["not an envelope"])[0]["error_reason"], "invalid_envelope")

    def test_payload_errors(self):
        cases = {
            "unit_mismatch": event(unit="F"),
            "future_event": event(event_time="2099-01-01T00:00:00Z"),
            "invalid_schema": event(value="25.0"),
            "unsupported_schema_version": event(schema_version=2),
            "scope_mismatch": event(zone_id=None),
            "invalid_timestamp": event(event_time="hôm qua Z"),
        }
        for reason, payload in cases.items():
            row = self.one(payload)
            self.assertEqual((row["error_reason"], row["quality"], row["status"]), (reason, "invalid", None), reason)

    def test_temperature_status_boundaries_match_contract(self):
        cases = {9.9: "critical", 10.0: "warning", 14.9: "warning", 15.0: "normal",
                 35.0: "normal", 35.1: "warning", 40.0: "warning", 40.1: "critical"}
        rows = self.parse([kafka_value(event(value=v)) for v in cases])
        self.assertEqual([r["status"] for r in rows], list(cases.values()))

    def test_light_status_depends_on_local_hours(self):
        # 07:00–17:00 giờ VN (UTC+7) là khung hoạt động; đầu khung tính, cuối khung không tính.
        cases = [("2026-11-05T15:00:00Z", 0.0, "normal"),     # 22:00 VN, ban đêm
                 ("2026-11-05T05:00:00Z", 20.0, "critical"),  # 12:00 VN, < 50 lux
                 ("2026-11-05T05:00:00Z", 500.0, "normal"),
                 ("2026-11-05T00:00:00Z", 20.0, "critical"),  # 07:00 VN
                 ("2026-11-05T10:00:00Z", 20.0, "normal")]    # 17:00 VN
        topic = "greenhouse/gh01/z1/sensor/light"
        rows = self.parse([kafka_value(event(sensor_type="light", unit="lux", device_id="gh01-z1-light",
                                             event_time=t, value=v), topic) for t, v, _ in cases])
        self.assertEqual([r["status"] for r in rows], [c[2] for c in cases])

    def test_water_level_and_water_flow(self):
        tank = dict(sensor_type="water_level", unit="%", scope="greenhouse", zone_id=None, device_id="gh01-water_level")
        topic = "greenhouse/gh01/_greenhouse/sensor/water_level"
        rows = self.parse([kafka_value(event(value=v, **tank), topic) for v in (99.0, 20.0, 10.0)])
        self.assertEqual([r["status"] for r in rows], ["normal", "warning", "critical"])
        flow = self.one(event(sensor_type="water_flow", unit="L/min", device_id="gh01-z1-water_flow", value=0.0))
        self.assertEqual((flow["quality"], flow["status"]), ("valid", "unknown"))  # cần trạng thái bơm

    def test_event_time_normalized_and_source_default(self):
        row = self.one(event(event_time="2026-11-05T08:00:00+07:00", source=...))
        self.assertEqual((row["event_time"], row["source"]), ("2026-11-05T01:00:00.000Z", "device"))

    def test_latest_per_key_ignores_invalid_and_breaks_ties_by_seq(self):
        from common.transforms import latest_per_key, parse_readings

        values = [kafka_value(event(event_time="2026-11-05T01:00:00Z", seq=1, value=20.0)),
                  kafka_value(event(event_time="2026-11-05T01:00:05Z", seq=2, value=21.0)),
                  kafka_value(event(event_time="2026-11-05T01:00:09Z", seq=3, value=500.0)),  # invalid, mới hơn
                  kafka_value(event(event_time="2026-11-05T01:00:05Z", seq=7, value=22.0)),   # cùng giờ, seq lớn
                  kafka_value(event(zone_id="z2", device_id="gh01-z2-temperature", value=30.0),
                              "greenhouse/gh01/z2/sensor/temperature"),
                  kafka_value(event(sensor_type="water_level", unit="%", scope="greenhouse", zone_id=None,
                                    device_id="gh01-water_level", value=50.0),
                              "greenhouse/gh01/_greenhouse/sensor/water_level")]
        df = self.spark.createDataFrame([(v,) for v in values], "value string")
        latest = {(r["zone_id"], r["sensor_type"]): r.asDict()
                  for r in latest_per_key(parse_readings(df, self.catalog, TZ)).collect()}
        self.assertEqual(set(latest), {("z1", "temperature"), ("z2", "temperature"), (None, "water_level")})
        z1 = latest[("z1", "temperature")]
        self.assertEqual((z1["value"], z1["seq"], z1["event_time"]), (22.0, 7, "2026-11-05T01:00:05.000Z"))

    def test_cassandra_rows_match_contract_table(self):
        import re
        from common.transforms import SENSOR_READINGS_COLUMNS, cassandra_rows, parse_readings

        cql = (ROOT / "packages/contracts/cql/schema.cql").read_text(encoding="utf-8")
        body = re.search(r"CREATE TABLE IF NOT EXISTS iot\.sensor_readings \((.*?)PRIMARY KEY", cql, re.S).group(1)
        columns = tuple(line.strip().split()[0] for line in body.splitlines() if line.strip())
        self.assertEqual(SENSOR_READINGS_COLUMNS, columns)

        values = [kafka_value(event(event_time="2026-11-05T23:59:59.500Z", seq=4)),
                  kafka_value(event(sensor_type="water_level", unit="%", scope="greenhouse", zone_id=None,
                                    device_id="gh01-water_level", value=50.0),
                              "greenhouse/gh01/_greenhouse/sensor/water_level"),
                  kafka_value(event(value=500.0))]  # invalid: không vào Cassandra
        df = self.spark.createDataFrame([(v,) for v in values], "value string")
        rows = [r.asDict() for r in cassandra_rows(parse_readings(df, self.catalog, TZ), "_greenhouse").collect()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(tuple(rows[0]), SENSOR_READINGS_COLUMNS)
        temp, tank = rows
        self.assertEqual((str(temp["day"]), temp["quality"], temp["seq"], temp["source"]),
                         ("2026-11-05", "valid", 4, "simulator"))
        self.assertEqual(temp["event_time"].isoformat(), "2026-11-05T23:59:59.500000")  # UTC (session tz)
        self.assertEqual((tank["zone_id"], tank["scope"], tank["status"]), ("_greenhouse", "greenhouse", "normal"))
        self.assertIsNotNone(temp["ingest_time"])

    def test_requires_utc_session(self):
        from common.transforms import parse_readings

        self.spark.conf.set("spark.sql.session.timeZone", TZ)
        try:
            with self.assertRaises(ValueError):
                parse_readings(self.spark.createDataFrame([("x",)], "value string"), self.catalog, "UTC")
        finally:
            self.spark.conf.set("spark.sql.session.timeZone", "UTC")


if __name__ == "__main__":
    unittest.main()
