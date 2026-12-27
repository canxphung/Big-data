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
from datetime import datetime, timedelta, timezone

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


def cql_columns(table):
    import re
    cql = (ROOT / "packages/contracts/cql/schema.cql").read_text(encoding="utf-8")
    body = re.search(rf"CREATE TABLE IF NOT EXISTS iot\.{table} \((.*?)PRIMARY KEY", cql, re.S).group(1)
    return tuple(line.strip().split()[0] for line in body.splitlines() if line.strip() and not line.strip().startswith("--"))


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
        topic = lambda e: f"greenhouse/{e['greenhouse_id']}/{e['zone_id'] or '_greenhouse'}/sensor/{e['sensor_type']}"  # noqa: E731
        rows = self.parse([kafka_value(f["event"], topic(f["event"])) for f in FIXTURES])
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

    def test_device_must_match_its_topic_and_ids(self):
        topic = "greenhouse/gh01/z1/sensor/temperature"
        tank = dict(sensor_type="water_level", unit="%", scope="greenhouse", zone_id=None, device_id="gh01-water_level",
                    value=50.0)
        cases = [
            (event(), topic, None),
            (event(), "greenhouse/gh07/z1/sensor/temperature", "identity_mismatch"),  # thiết bị gh07 khai là gh01
            (event(), "greenhouse/gh01/z2/sensor/temperature", "identity_mismatch"),
            (event(), "greenhouse/gh01/z1/sensor/humidity", "identity_mismatch"),
            (event(device_id="gh07-z1-temperature"), topic, "identity_mismatch"),
            (event(device_id="gh01-z1-humidity"), topic, "identity_mismatch"),
            (event(device_id="gh07-z1-temperature", value=999.0), topic, "identity_mismatch"),  # trước out_of_range
            (event(**tank), "greenhouse/gh01/_greenhouse/sensor/water_level", None),
            (event(**tank), "greenhouse/gh01/z1/sensor/water_level", "identity_mismatch"),
        ]
        rows = self.parse([kafka_value(payload, t) for payload, t, _ in cases])
        self.assertEqual([r["error_reason"] for r in rows], [reason for _, _, reason in cases])

        # Replay/backfill ghi thẳng Kafka: envelope không có mqtt_topic, chỉ còn device_id để đối chiếu.
        def without_topic(payload):
            return json.dumps({**json.loads(kafka_value(payload)), "ingest_channel": "backfill", "mqtt_topic": None})

        rows = self.parse([without_topic(event()), without_topic(event(**tank)),
                           without_topic(event(device_id="gh07-z1-temperature"))])
        self.assertEqual([r["error_reason"] for r in rows], [None, None, "identity_mismatch"])

    def test_every_simulator_device_passes_the_identity_check(self):
        # Luật identity_mismatch mà lệch với simulator thì toàn bộ dữ liệu thật bị coi là invalid.
        sys.path.insert(0, str(ROOT / "bigdata" / "simulator"))
        from greenhouse_sim.catalog import load_catalog
        from greenhouse_sim.simulation import Simulation

        start = datetime.now(timezone.utc) - timedelta(minutes=10)
        sim = Simulation(load_catalog(ROOT / "packages/contracts/sensor_catalog.json"), greenhouses=3,
                         zones_per_greenhouse=4, seed=7, start=start, boot_id="boot-test", max_catch_up_s=None)
        first = {}  # một bản tin cho mỗi thiết bị
        for out in sim.advance(start + timedelta(minutes=6)):
            if "/sensor/" in out.topic:
                first.setdefault(out.json()["device_id"], out)
        self.assertEqual(set(first), {d.device_id for d in sim.devices})
        rows = self.parse([kafka_value(out.json(), out.topic) for out in first.values()])
        self.assertEqual({(r["quality"], r["error_reason"]) for r in rows}, {("valid", None)})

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
        flow = self.one(event(sensor_type="water_flow", unit="L/min", device_id="gh01-z1-water_flow", value=0.0),
                        "greenhouse/gh01/z1/sensor/water_flow")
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

    def test_aggregate_1m_counts_each_message_once(self):
        from common.transforms import SENSOR_AGG_1M_COLUMNS, agg_rows, aggregate_1m, parse_readings

        self.assertEqual(SENSOR_AGG_1M_COLUMNS, cql_columns("sensor_agg_1m"))
        dup = event(event_time="2026-11-05T10:00:10Z", value=20.0)
        values = [kafka_value(dup), kafka_value(dup),  # at-least-once: bản trùng không được đếm hai lần
                  kafka_value(event(event_time="2026-11-05T10:00:40Z", value=24.0)),
                  kafka_value(event(event_time="2026-11-05T10:01:05Z", value=30.0)),
                  kafka_value(event(event_time="2026-11-05T10:00:50Z", value=500.0)),  # invalid
                  kafka_value(event(sensor_type="water_level", unit="%", scope="greenhouse", zone_id=None,
                                    device_id="gh01-water_level", event_time="2026-11-05T10:00:30Z", value=70.0),
                              "greenhouse/gh01/_greenhouse/sensor/water_level")]
        df = self.spark.createDataFrame([(v,) for v in values], "value string")
        rows = {(r["zone_id"], r["sensor_type"], r["window_start"].isoformat()): r.asDict()
                for r in agg_rows(aggregate_1m(parse_readings(df, self.catalog, TZ), "_greenhouse")).collect()}
        first = rows[("z1", "temperature", "2026-11-05T10:00:00")]
        self.assertEqual((first["count"], first["avg_value"], first["min_value"], first["max_value"]), (2, 22.0, 20.0, 24.0))
        self.assertEqual((first["window_end"].isoformat(), str(first["day"]), first["is_final"]),
                         ("2026-11-05T10:01:00", "2026-11-05", True))
        self.assertAlmostEqual(first["stddev_value"], 2.8284271, places=5)
        second = rows[("z1", "temperature", "2026-11-05T10:01:00")]
        self.assertEqual((second["count"], second["stddev_value"]), (1, None))  # một mẫu: không có độ lệch chuẩn
        self.assertEqual(rows[("_greenhouse", "water_level", "2026-11-05T10:00:00")]["count"], 1)
        self.assertEqual(tuple(first), SENSOR_AGG_1M_COLUMNS)

    def test_aggregate_1m_keeps_devices_that_share_a_message_id(self):
        # Thiết bị thật có thể đánh số message_id 1, 2, 3: chỉ gửi lại từ cùng thiết bị, cùng lần khởi động mới là trùng.
        from common.transforms import agg_rows, aggregate_1m, parse_readings

        at = dict(message_id="1", event_time="2026-11-05T10:00:10Z")
        gh07 = event(**at, greenhouse_id="gh07", device_id="gh07-z1-temperature", value=30.0)
        values = [kafka_value(event(**at, value=20.0)), kafka_value(event(**at, value=20.0)),
                  kafka_value(event(**at, value=24.0, boot_id="b2")),
                  kafka_value(gh07, "greenhouse/gh07/z1/sensor/temperature")]
        df = self.spark.createDataFrame([(v,) for v in values], "value string")
        rows = {r["greenhouse_id"]: (r["count"], r["avg_value"])
                for r in agg_rows(aggregate_1m(parse_readings(df, self.catalog, TZ), "_greenhouse")).collect()}
        self.assertEqual(rows, {"gh01": (2, 22.0), "gh07": (1, 30.0)})

    def test_parse_pump_states_keeps_only_on_off(self):
        from common.transforms import ALERT_INPUT_COLUMNS, parse_pump_states

        topic = "greenhouse/gh02/z3/actuator/pump/state"
        state = lambda s, t: {"command_id": None, "state": s, "event_time": t, "boot_id": "b", "seq": 1}
        values = [kafka_value(state("on", "2026-11-05T10:00:00.250Z"), topic),
                  kafka_value(state("rejected", "2026-11-05T10:00:01Z"), topic),
                  kafka_value(state("off", "2026-11-05T10:00:02"), topic),  # thiếu timezone
                  kafka_value(b"{broken", topic),
                  kafka_value(state("off", "2026-11-05T10:00:03Z"))]  # topic cảm biến, không phải actuator
        df = self.spark.createDataFrame([(v,) for v in values], "value string")
        rows = [r.asDict() for r in parse_pump_states(df).collect()]
        self.assertEqual([(r["greenhouse_id"], r["zone_id"], r["sensor_type"], r["kind"], r["pump_state"], r["ts"])
                          for r in rows],
                         [("gh02", "z3", "water_flow", "pump", "on",
                           int(datetime(2026, 11, 5, 10, 0, 0, 250000, tzinfo=timezone.utc).timestamp() * 1000))])
        self.assertEqual(tuple(rows[0]), ALERT_INPUT_COLUMNS)

    def test_alert_inputs_skip_devices_claiming_another_identity(self):
        # Nếu nhận, thiết bị gh07 khai là gh01 sẽ làm gh01 trông như vẫn gửi và che mất device_silent.
        from common.transforms import alert_inputs_from_readings, parse_readings

        values = [kafka_value(event(value=21.0)),
                  kafka_value(event(value=22.0), "greenhouse/gh07/z1/sensor/temperature")]
        df = self.spark.createDataFrame([(v,) for v in values], "value string")
        rows = alert_inputs_from_readings(parse_readings(df, self.catalog, TZ)).collect()
        self.assertEqual([r["value"] for r in rows], [21.0])

    def test_alert_inputs_skip_untrusted_event_time(self):
        # Bản năm 2099 lọt vào luật cảnh báo sẽ làm mọi bản thật sau đó của thiết bị bị coi là trễ.
        from common.transforms import alert_inputs_from_readings, parse_readings

        values = [kafka_value(event(event_time="2026-11-05T01:00:00Z")),
                  kafka_value(event(value=999.0, event_time="2026-11-05T01:00:05Z")),  # out_of_range: vẫn vào
                  kafka_value(event(event_time="2099-01-01T00:00:00Z")),               # future_event
                  kafka_value(event(event_time="2026-11-05T01:00:10")),                # naive_timestamp
                  kafka_value(b"{broken")]
        readings = parse_readings(self.spark.createDataFrame([(v,) for v in values], "value string"), self.catalog, TZ)
        rows = alert_inputs_from_readings(readings).orderBy("ts").collect()
        self.assertEqual([(r["quality"], r["error_reason"]) for r in rows],
                         [("valid", None), ("invalid", "out_of_range")])

    def test_future_event_is_relative_to_ingest_time(self):
        # So với ingest_time của bridge, không với giờ chạy: đọc lại (đọc bù backlog, batch) lúc nào cũng cùng kết quả.
        ingest = datetime(2026, 11, 5, 1, 0, 0, tzinfo=timezone.utc)

        def value(event_time):
            env = build_envelope("greenhouse/gh01/z1/sensor/temperature", json.dumps(event(event_time=event_time)).encode(),
                                 qos=1, retain=False, dup=False, ingest_time=ingest, ingest_channel="mqtt",
                                 bridge_id="test", greenhouse_scope_key="_greenhouse", max_payload_bytes=65536)
            return env.value.decode()

        rows = self.parse([value("2026-11-05T01:00:59Z"), value("2026-11-05T01:01:01Z")])
        self.assertEqual([r["error_reason"] for r in rows], [None, "future_event"])

    def test_alert_rows_keep_last_transition_per_alert(self):
        from common.schemas import ALERT_EVENT_SCHEMA
        from common.transforms import ALERT_EVENT_FIELDS, ALERTS_COLUMNS, alert_rows

        self.assertEqual(ALERTS_COLUMNS, cql_columns("alerts"))
        base = dict(schema_version=1, alert_id="a" * 24, greenhouse_id="gh01", zone_id=None, device_id="gh01-water_level",
                    sensor_type="water_level", rule="threshold", severity="warning", value=20.0, threshold=30.0,
                    message="m", started_at="2026-11-05T10:00:00.000Z")
        events = [dict(base, transition="opened", event_time="2026-11-05T10:00:00.000Z", resolved=False, resolved_at=None),
                  dict(base, transition="resolved", event_time="2026-11-05T10:03:00.000Z", resolved=True,
                       resolved_at="2026-11-05T10:03:00.000Z")]
        df = self.spark.createDataFrame([tuple(e[f] for f in ALERT_EVENT_FIELDS) for e in events], ALERT_EVENT_SCHEMA)
        rows = [r.asDict() for r in alert_rows(df, "_greenhouse").collect()]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["resolved"], row["zone_id"], str(row["day"]), row["event_time"].isoformat()),
                         (True, "_greenhouse", "2026-11-05", "2026-11-05T10:00:00"))
        self.assertEqual(row["resolved_at"].isoformat(), "2026-11-05T10:03:00")
        self.assertEqual(tuple(row), ALERTS_COLUMNS)

    def test_alert_function_round_trips_state_and_sets_timeout(self):
        import pandas as pd
        from common.transforms import ALERT_EVENT_FIELDS, ALERT_INPUT_COLUMNS
        from streaming.alert_stream import make_alert_function

        class FakeState:
            def __init__(self):
                self.value, self.timeout, self.hasTimedOut = None, None, False

            @property
            def exists(self):
                return self.value is not None

            @property
            def get(self):
                return self.value

            def update(self, value):
                self.value = value

            def setTimeoutDuration(self, ms):
                self.timeout = ms

        handle = make_alert_function({s["sensor_type"]: s for s in CATALOG["sensors"]})
        state = FakeState()
        rows = [("gh01", "z1", "temperature", "reading", 1762336800000 + i * 5000, 41.0, "critical", "valid", None, None)
                for i in range(3)]
        out = list(handle(("gh01", "z1", "temperature"), iter([pd.DataFrame(rows, columns=list(ALERT_INPUT_COLUMNS))]), state))
        self.assertEqual(len(out), 1)
        self.assertEqual(list(out[0].columns), list(ALERT_EVENT_FIELDS))
        self.assertEqual((out[0].iloc[0]["rule"], out[0].iloc[0]["severity"]), ("threshold", "critical"))
        self.assertEqual(state.timeout, 15000)  # stale_after_s của temperature
        state.hasTimedOut = True
        silent = list(handle(("gh01", "z1", "temperature"), iter([]), state))
        self.assertEqual(silent[0].iloc[0]["rule"], "device_silent")

    def test_quality_counts_with_samples_in_one_job(self):
        from common.transforms import parse_readings
        from streaming.stream_processor import quality_counts_with_samples

        values = [kafka_value(event(event_time=f"2026-11-05T01:00:{i:02d}.000Z")) for i in range(5)]
        values += [kafka_value(event(unit="F")), "not an envelope"]
        readings = parse_readings(self.spark.createDataFrame([(v,) for v in values], "value string"), self.catalog, TZ)
        total, invalid, samples = quality_counts_with_samples(readings, 3)
        self.assertEqual((total, invalid), (7, {"unit_mismatch": 1, "invalid_envelope": 1}))
        self.assertEqual(len(samples), 3)  # cắt còn sample_limit, chỉ lấy bản valid
        start = int(datetime(2026, 11, 5, 1, 0, tzinfo=timezone.utc).timestamp() * 1000)
        for event_ms, ingest_ms in samples:
            self.assertTrue(start <= event_ms < start + 5000)
            self.assertGreater(ingest_ms, event_ms)  # ingest_time của bridge là lúc chạy test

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
