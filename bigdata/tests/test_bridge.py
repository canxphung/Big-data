"""Unit test bridge MQTT → Kafka (A02-04): envelope, thứ tự ACK, không ACK trước khi Kafka xác nhận.

Chạy: python3 -m unittest discover -s bigdata/tests -v   (không cần broker, paho hay confluent-kafka)
"""
import base64
import hashlib
import json
import pathlib
import sys
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "ingestion"))

from mqtt_bridge import envelope as env  # noqa: E402
from mqtt_bridge.acks import AckTracker  # noqa: E402
from mqtt_bridge.config import BridgeConfig, from_env, load_greenhouse_scope_key  # noqa: E402
from mqtt_bridge.downlink import DownlinkBridge, command_topic  # noqa: E402
from mqtt_bridge.metrics import Metrics, render_prometheus  # noqa: E402
from mqtt_bridge.uplink import UplinkBridge  # noqa: E402

CATALOG_PATH = ROOT / "packages" / "contracts" / "sensor_catalog.json"
SCOPE_KEY = json.loads(CATALOG_PATH.read_text())["topology"]["greenhouse_scope_key"]
FIXTURES = json.loads((ROOT / "packages" / "contracts" / "fixtures" / "sensor_events.json").read_text())
NOW = datetime(2026, 12, 3, 1, 2, 3, 456000, tzinfo=timezone.utc)
ZONE_TOPIC = "greenhouse/gh01/z2/sensor/soil_moisture"
STATE_TOPIC = "greenhouse/gh01/z1/actuator/pump/state"
RESULT_TOPIC = "greenhouse/gh01/z1/actuator/pump/result"
STATE_PAYLOAD = b'{"command_id":"c-1","state":"on","event_time":"2026-12-03T01:02:03.000Z","boot_id":"b1","seq":2}'
RESULT_PAYLOAD = b'{"command_id":"c-1","result":"applied","reason":null,"event_time":"2026-12-03T01:02:03.000Z","boot_id":"b1","seq":1}'
TANK_TOPIC = f"greenhouse/gh01/{SCOPE_KEY}/sensor/water_level"


def build(payload: bytes, topic: str = ZONE_TOPIC, max_payload_bytes: int = 65536) -> env.Envelope:
    return env.build_envelope(topic, payload, qos=1, retain=False, dup=False, ingest_time=NOW,
                              ingest_channel="mqtt", bridge_id="bridge-test", greenhouse_scope_key=SCOPE_KEY,
                              max_payload_bytes=max_payload_bytes)


def doc(envelope: env.Envelope) -> dict:
    return json.loads(envelope.value)


class EnvelopeTest(unittest.TestCase):
    def test_valid_event_keeps_exact_bytes_and_keys_by_device_id(self):
        raw = b'{"device_id": "gh01-z2-soil_moisture", "value": 41.30,  "message_id": "m-1"}'
        e = build(raw)
        d = doc(e)
        self.assertEqual(e.key, b"gh01-z2-soil_moisture")
        self.assertEqual((d["key_source"], d["parse_error"], d["payload_encoding"]), ("payload", None, "text"))
        self.assertEqual(env.decode_payload(d), raw)  # giữ nguyên khoảng trắng, "41.30"
        self.assertEqual(d["ingest_time"], "2026-12-03T01:02:03.456Z")
        self.assertEqual((d["mqtt_topic"], d["mqtt_qos"], d["payload_bytes"]), (ZONE_TOPIC, 1, len(raw)))

    def test_contract_fixtures_round_trip(self):
        for fixture in FIXTURES:
            raw = json.dumps(fixture["event"]).encode()
            e = build(raw)
            self.assertEqual(env.decode_payload(doc(e)), raw, fixture["id"])
            self.assertIsNone(e.parse_error, fixture["id"])  # bridge không validate nghiệp vụ
            device_id = fixture["event"].get("device_id")
            if device_id and env.DEVICE_ID_RE.match(device_id):
                self.assertEqual(e.key, device_id.encode(), fixture["id"])

    def test_broken_json_falls_back_to_topic_key(self):
        e = build(b'{"device_id": "gh01-z2-soil_moisture", "value": ')
        self.assertEqual((e.key, e.parse_error, e.key_source), (b"gh01-z2-soil_moisture", "invalid_json", "topic"))
        self.assertEqual(env.decode_payload(doc(e)), b'{"device_id": "gh01-z2-soil_moisture", "value": ')

    def test_greenhouse_scope_topic_key_has_no_zone(self):
        self.assertEqual(build(b"not json", TANK_TOPIC).key, b"gh01-water_level")

    def test_nan_is_not_json(self):
        e = build(b'{"device_id": "gh01-z2-soil_moisture", "value": NaN}')
        self.assertEqual((e.parse_error, e.key_source), ("invalid_json", "topic"))

    def test_non_object_and_bad_device_id(self):
        self.assertEqual(build(b"[1, 2]").parse_error, "not_object")
        e = build(b'{"device_id": "../../etc"}')
        self.assertEqual((e.parse_error, e.key_source, e.key), (None, "topic", b"gh01-z2-soil_moisture"))

    def test_non_utf8_payload_is_base64(self):
        raw = b"\xff\xfe\x00binary"
        d = doc(build(raw))
        self.assertEqual((d["parse_error"], d["payload_encoding"]), ("invalid_utf8", "base64"))
        self.assertEqual(env.decode_payload(d), raw)

    def test_oversized_payload_keeps_preview_and_hash(self):
        raw = b"x" * 5000
        d = doc(build(raw, max_payload_bytes=4096))
        self.assertEqual((d["parse_error"], d["payload_truncated"], d["payload_bytes"]), ("payload_too_large", True, 5000))
        self.assertEqual(base64.b64decode(d["payload"]), raw[:env.PREVIEW_BYTES])
        self.assertEqual(d["payload_sha256"], hashlib.sha256(raw).hexdigest())

    def test_actuator_topics_key_by_zone(self):
        for topic, payload in ((STATE_TOPIC, STATE_PAYLOAD), (RESULT_TOPIC, RESULT_PAYLOAD), (STATE_TOPIC, b"{broken")):
            e = build(payload, topic)
            self.assertEqual((e.key, e.key_source), (b"gh01-z1", "topic"), topic)
        self.assertIsNone(env.actuator_key("greenhouse/gh01/z1/actuator/pump/other"))
        self.assertIsNone(env.actuator_key("greenhouse/+/z1/actuator/pump/state"))

    def test_unexpected_topic_uses_topic_as_key(self):
        e = build(b"{}", "lab/sensor/x")
        self.assertEqual((e.key, e.key_source), (b"lab/sensor/x", "mqtt_topic"))

    def test_scope_key_comes_from_catalog(self):
        self.assertEqual(load_greenhouse_scope_key({"SENSOR_CATALOG_PATH": str(CATALOG_PATH)}), SCOPE_KEY)

    def test_every_branch_matches_raw_envelope_schema(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema chưa cài")
        schema_path = ROOT / "packages/contracts/schemas/raw_envelope.v1.schema.json"
        validator = jsonschema.Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8")))
        cases = [build(json.dumps(FIXTURES[0]["event"]).encode()), build(b'{"value": '),
                 build(b"[1]"), build(b"\xff\xfe"), build(b"x" * 5000, max_payload_bytes=4096),
                 build(b"{}", "lab/sensor/x"), build(b"not json", TANK_TOPIC),
                 build(STATE_PAYLOAD, STATE_TOPIC), build(RESULT_PAYLOAD, RESULT_TOPIC)]
        for e in cases:
            d = doc(e)
            self.assertEqual([err.message for err in validator.iter_errors(d)], [], d["payload"][:40])
            self.assertEqual(d["key"].encode(), e.key)
            self.assertEqual(d["ingest_channel"], "mqtt")
            self.assertNotIn("source", d)


class AckTrackerTest(unittest.TestCase):
    def setUp(self):
        self.tracker = AckTracker(clock=lambda: 0.0)
        self.sent = []

    def release(self):
        return self.tracker.release(lambda mid, qos: self.sent.append(mid))

    def test_acks_in_receive_order_only_after_delivery(self):
        e1, e2, e3 = (self.tracker.track(mid, 1) for mid in (1, 2, 3))
        self.tracker.mark_delivered(e2)
        self.tracker.mark_delivered(e3)
        self.assertEqual(self.release(), (0, 0))  # tin 1 chưa vào Kafka → không ACK 2, 3
        self.tracker.mark_delivered(e1)
        self.assertEqual(self.release(), (3, 0))
        self.assertEqual(self.sent, [1, 2, 3])
        self.assertEqual(self.tracker.pending(), 0)

    def test_messages_from_previous_connection_are_never_acked(self):
        old = self.tracker.track(7, 1)
        self.tracker.new_connection()  # mất kết nối: packet id 7 có thể bị dùng lại
        new = self.tracker.track(7, 1)
        self.tracker.mark_delivered(old)
        self.tracker.mark_delivered(new)
        self.assertEqual(self.release(), (1, 1))
        self.assertEqual(self.sent, [7])

    def test_qos0_needs_no_ack(self):
        self.tracker.mark_delivered(self.tracker.track(0, 0))
        self.assertEqual(self.release(), (0, 0))
        self.assertEqual(self.tracker.pending(), 0)


class FakeError:
    def __init__(self, name="UNKNOWN_TOPIC_OR_PART", fatal=False):
        self._name, self._fatal = name, fatal

    def name(self):
        return self._name

    def fatal(self):
        return self._fatal

    def __str__(self):
        return self._name


class FakeProducer:
    def __init__(self):
        self.records = []  # [topic, key, value, on_delivery, done]
        self.buffer_errors = 0

    def produce(self, topic, key, value, on_delivery):
        if self.buffer_errors:
            self.buffer_errors -= 1
            raise BufferError("queue full")
        self.records.append([topic, key, value, on_delivery, False])

    def deliver(self, index=None, err=None):
        for i, record in enumerate(self.records):
            if not record[4] and (index is None or i == index):
                record[4] = True
                record[3](err, None)

    def poll(self, _timeout):
        return 0

    def flush(self, _timeout):
        self.deliver()
        return 0

    def __len__(self):
        return sum(1 for r in self.records if not r[4])


class UplinkBridgeTest(unittest.TestCase):
    def setUp(self):
        self.config = BridgeConfig(greenhouse_scope_key=SCOPE_KEY, client_id="bridge-test")
        self.producer = FakeProducer()
        self.bridge = UplinkBridge(self.config, self.producer, clock=lambda: NOW, sleep=lambda _s: None)
        self.acks = []
        self.bridge.attach(lambda mid, qos: self.acks.append(mid))
        self.bridge.on_connect(session_present=False)

    def message(self, mid, payload=b'{"device_id": "gh01-z2-soil_moisture"}', topic=ZONE_TOPIC):
        self.bridge.on_message(topic, payload, 1, False, False, mid)

    def test_no_ack_until_kafka_confirms(self):
        self.message(1)
        self.message(2)
        self.bridge.pump(0)
        self.assertEqual(self.acks, [])  # Kafka ngừng: tin giữ lại, broker không nhận ACK
        self.assertEqual(self.bridge.health()["pending"], 2)
        self.producer.deliver()
        self.bridge.pump(0)
        self.assertEqual(self.acks, [1, 2])
        topic, key, value, *_ = self.producer.records[0]
        self.assertEqual((topic, key), ("iot.sensor.raw", b"gh01-z2-soil_moisture"))
        self.assertEqual(json.loads(value)["bridge_id"], "bridge-test")

    def test_actuator_messages_go_to_their_kafka_topics(self):
        self.message(1)
        self.bridge.on_message(STATE_TOPIC, STATE_PAYLOAD, 1, True, False, 2)  # state retained
        self.message(3, RESULT_PAYLOAD, RESULT_TOPIC)
        routed = [(topic, key, json.loads(value)["mqtt_retain"]) for topic, key, value, *_ in self.producer.records]
        self.assertEqual(routed, [("iot.sensor.raw", b"gh01-z2-soil_moisture", False),
                                  ("iot.actuator.state", b"gh01-z1", True),
                                  ("iot.actuator.results", b"gh01-z1", False)])
        self.producer.deliver()
        self.bridge.pump(0)
        self.assertEqual(self.acks, [1, 2, 3])  # cùng bảo đảm ACK-sau-Kafka như cảm biến

    def test_reconnect_before_delivery_skips_ack_and_acks_redelivery(self):
        self.message(5)
        self.bridge.on_disconnect()
        self.bridge.on_connect(session_present=True)
        self.message(5)  # broker gửi lại cùng tin (có thể cùng packet id)
        self.producer.deliver()
        self.bridge.pump(0)
        self.assertEqual(self.acks, [5])
        self.assertEqual(self.bridge.metrics.snapshot()["stale_unacked"], 1)
        self.assertEqual(len(self.producer.records), 2)  # trùng trong Kafka, Spark loại theo message_id

    def test_permanent_delivery_error_is_fatal_and_blocks_later_acks(self):
        self.message(1)
        self.message(2)
        self.producer.deliver(index=0, err=FakeError("UNKNOWN_TOPIC_OR_PART"))
        self.producer.deliver(index=1)
        self.bridge.pump(0)
        self.assertEqual(self.acks, [])
        self.assertIn("UNKNOWN_TOPIC_OR_PART", self.bridge.fatal)
        self.assertEqual(self.bridge.health()["status"], "fatal")
        self.message(3)
        self.assertEqual(len(self.producer.records), 2)  # sau fatal không nhận thêm

    def test_kafka_fatal_error_stops_bridge(self):
        self.bridge.on_kafka_error(FakeError("_ALL_BROKERS_DOWN"))
        self.assertIsNone(self.bridge.fatal)
        self.assertFalse(self.bridge.metrics.snapshot()["kafka_up"])
        self.bridge.on_kafka_error(FakeError("OUT_OF_ORDER_SEQUENCE_NUMBER", fatal=True))
        self.assertIsNotNone(self.bridge.fatal)

    def test_buffer_full_retries_instead_of_dropping(self):
        self.producer.buffer_errors = 3
        self.message(1)
        self.assertEqual(len(self.producer.records), 1)

    def test_malformed_payload_is_forwarded_and_counted(self):
        self.message(1, payload=b"{oops")
        self.producer.deliver()
        self.bridge.pump(0)
        self.assertEqual(self.acks, [1])
        self.assertEqual(self.bridge.metrics.snapshot()["parse_errors"], {"invalid_json": 1})

    def test_sys_topics_feed_metrics_not_kafka(self):
        self.bridge.on_message("$SYS/broker/publish/messages/dropped", b"12", 0, True, False, 0)
        self.assertEqual(self.producer.records, [])
        self.assertEqual(self.bridge.metrics.snapshot()["broker"], {"broker_dropped_messages": 12.0})

    def test_drain_acks_in_flight_and_ignores_new_messages(self):
        self.message(1)
        self.assertEqual(self.bridge.drain(1), 0)
        self.assertEqual(self.acks, [1])
        self.message(2)
        self.assertEqual(len(self.producer.records), 1)  # không ACK, broker gửi lại lần sau

    def test_health_and_prometheus_output(self):
        self.bridge.on_disconnect()
        self.assertEqual(self.bridge.health()["status"], "mqtt_disconnected")
        self.message(1)
        text = render_prometheus(self.bridge.metrics.snapshot(), self.bridge.gauges())
        self.assertIn("bridge_mqtt_messages_received_total 1", text)
        self.assertIn("bridge_pending_messages 1", text)


class FakeMessage:
    def __init__(self, value, offset):
        self._value, self._offset = value, offset

    def value(self):
        return self._value

    def error(self):
        return None

    def topic(self):
        return "iot.actuator.commands"

    def partition(self):
        return 0

    def offset(self):
        return self._offset


class FakeConsumer:
    def __init__(self, values):
        self.queue = [FakeMessage(v, i) for i, v in enumerate(values)]
        self.committed = []
        self.poll_timeouts = []

    def poll(self, timeout):
        self.poll_timeouts.append(timeout)
        return self.queue.pop(0) if self.queue else None

    def commit(self, message, asynchronous):
        self.committed.append(message.offset())


class FakeInfo:
    def __init__(self):
        self.done = False

    def is_published(self):
        return self.done


def pump_command(**over):
    cmd = {"command_id": "c-1", "greenhouse_id": "gh01", "zone_id": "z1", "action": "on", "duration_s": 60,
           "issued_at": "2026-12-03T01:00:00Z", "expires_at": "2026-12-03T01:05:00Z", "actor": "user",
           "correlation_id": "corr"}
    cmd.update(over)
    return json.dumps(cmd).encode()


class DownlinkTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.connected = True
        self.sent = []

    def make(self, values):
        self.consumer = FakeConsumer(values)

        def publish(topic, payload):
            info = FakeInfo()
            self.sent.append((topic, payload, info))
            return info

        self.downlink = DownlinkBridge(self.consumer, publish, lambda: self.connected, monotonic=lambda: self.now)
        return self.downlink

    def test_kafka_poll_has_bounded_positive_timeout(self):
        d = self.make([])
        d.step()
        self.assertEqual(self.consumer.poll_timeouts, [0.1])

    def test_command_topic_rejects_bad_ids(self):
        self.assertEqual(command_topic(pump_command()), "greenhouse/gh01/z1/cmd/pump")
        for bad in (pump_command(zone_id="+"), pump_command(greenhouse_id="gh01/z1/#"), pump_command(zone_id=None),
                    pump_command(command_id=""), b"[1]", b"{not json", None):
            self.assertIsNone(command_topic(bad), bad)

    def test_commits_only_after_puback(self):
        d = self.make([pump_command(), pump_command(command_id="c-2")])
        d.step()
        d.step()
        self.assertEqual([(t, json.loads(p)["command_id"]) for t, p, _ in self.sent], [("greenhouse/gh01/z1/cmd/pump", "c-1")])
        self.assertEqual(self.consumer.committed, [])  # chưa có PUBACK
        d.step()
        self.assertEqual(len(self.sent), 1)  # lệnh sau chờ lệnh trước: giữ thứ tự
        self.sent[0][2].done = True
        d.step()
        self.assertEqual((self.consumer.committed, d.forwarded), ([0], 1))
        d.step()
        d.step()
        self.assertEqual(json.loads(self.sent[1][1])["command_id"], "c-2")

    def test_waits_while_mqtt_disconnected_and_republishes_without_puback(self):
        d = self.make([pump_command()])
        self.connected = False
        d.step()
        d.step()
        self.assertEqual(self.sent, [])
        self.connected = True
        d.step()
        self.now = 20.0  # quá republish_after_s mà chưa PUBACK
        d.step()
        d.step()
        self.assertEqual((len(self.sent), d.republished, self.consumer.committed), (2, 1, []))
        self.sent[1][2].done = True
        d.step()
        self.assertEqual(self.consumer.committed, [0])

    def test_invalid_command_is_skipped_and_committed(self):
        d = self.make([b"{broken", pump_command(zone_id="#")])
        d.step()
        d.step()
        self.assertEqual((self.sent, self.consumer.committed, d.invalid), ([], [0, 1], 2))


class ConfigTest(unittest.TestCase):
    def test_producer_never_drops_and_is_idempotent(self):
        conf = BridgeConfig(greenhouse_scope_key=SCOPE_KEY).producer_config()
        self.assertEqual((conf["acks"], conf["enable.idempotence"], conf["message.timeout.ms"]), ("all", True, 0))

    def test_env_and_secrets(self):
        cfg = from_env({"SENSOR_CATALOG_PATH": str(CATALOG_PATH), "BRIDGE_SHARE_GROUP": "bridge",
                        "KAFKA_SECURITY_PROTOCOL": "SASL_SSL", "KAFKA_SASL_MECHANISM": "PLAIN",
                        "KAFKA_SASL_USERNAME": "app", "KAFKA_SASL_PASSWORD": "s3cret-value",
                        "MQTT_PASSWORD": "mqtt-secret"})
        self.assertEqual(cfg.subscription, "$share/bridge/greenhouse/+/+/sensor/+")
        self.assertEqual(cfg.producer_config()["sasl.password"], "s3cret-value")
        self.assertNotIn("s3cret-value", repr(cfg))
        self.assertNotIn("mqtt-secret", repr(cfg))
        with self.assertRaises(ValueError):
            from_env({"SENSOR_CATALOG_PATH": str(CATALOG_PATH), "BRIDGE_RECEIVE_MAXIMUM": "0"})

    def test_actuator_subscriptions_and_switch(self):
        cfg = from_env({"SENSOR_CATALOG_PATH": str(CATALOG_PATH)})
        self.assertEqual(cfg.subscriptions, ["greenhouse/+/+/sensor/+", "greenhouse/+/+/actuator/pump/state",
                                             "greenhouse/+/+/actuator/pump/result", "sim/ground_truth"])
        self.assertEqual(cfg.kafka_topics, ["iot.sensor.raw", "iot.actuator.state", "iot.actuator.results",
                                            "iot.sim.ground_truth"])
        self.assertEqual(cfg.kafka_topic_for("sim/ground_truth"), "iot.sim.ground_truth")
        off = from_env({"SENSOR_CATALOG_PATH": str(CATALOG_PATH), "BRIDGE_ACTUATOR_UPLINK": "false",
                        "BRIDGE_GROUND_TRUTH_UPLINK": "false"})
        self.assertEqual((off.subscriptions, off.kafka_topic_for(STATE_TOPIC), off.kafka_topic_for("sim/ground_truth")),
                         (["greenhouse/+/+/sensor/+"], "iot.sensor.raw", "iot.sensor.raw"))
        shared = from_env({"SENSOR_CATALOG_PATH": str(CATALOG_PATH), "BRIDGE_SHARE_GROUP": "b"})
        self.assertTrue(all(f.startswith("$share/b/") for f in shared.subscriptions))

    def test_downlink_consumer_never_auto_commits(self):
        cfg = from_env({"SENSOR_CATALOG_PATH": str(CATALOG_PATH), "KAFKA_SECURITY_PROTOCOL": "SASL_SSL",
                        "KAFKA_SASL_MECHANISM": "PLAIN", "KAFKA_SASL_USERNAME": "app", "KAFKA_SASL_PASSWORD": "pw"})
        conf = cfg.consumer_config()
        self.assertEqual((conf["enable.auto.commit"], conf["auto.offset.reset"], conf["group.id"]),
                         (False, "earliest", "bridge-downlink"))
        self.assertEqual(conf["sasl.password"], "pw")
        self.assertFalse(from_env({"SENSOR_CATALOG_PATH": str(CATALOG_PATH), "BRIDGE_DOWNLINK": "0"}).downlink)

    def test_ingest_channel_is_validated(self):
        self.assertEqual(from_env({"SENSOR_CATALOG_PATH": str(CATALOG_PATH)}).ingest_channel, "mqtt")
        with self.assertRaises(ValueError):
            from_env({"SENSOR_CATALOG_PATH": str(CATALOG_PATH), "BRIDGE_SOURCE": "simulator"})


if __name__ == "__main__":
    unittest.main()
