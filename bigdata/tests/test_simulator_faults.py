"""Chèn lỗi của simulator (A02-03, ADR-0008): từng loại lỗi, lệnh MQTT, ground truth đúng schema, tái lập theo seed,
không làm lệch mô hình vật lý.

Chạy: python3 -m unittest discover -s bigdata/tests -v   (không cần broker hay paho)
"""
import json
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "simulator"))

from greenhouse_sim.catalog import load_catalog  # noqa: E402
from greenhouse_sim.faults import (COMMAND_TOPIC, CONTROL_NODE, GROUND_TRUTH_TOPIC, LEAK_LPM,  # noqa: E402
                                   FaultConfig, silence_gap_s)
from greenhouse_sim.simulation import Simulation, iso_utc  # noqa: E402

try:
    import jsonschema
except ImportError:  # chạy được không cần jsonschema; khi đó bỏ bước kiểm schema
    jsonschema = None

CATALOG = load_catalog(ROOT / "packages" / "contracts" / "sensor_catalog.json")
GT_SCHEMA = json.loads((ROOT / "packages/contracts/schemas/ground_truth.v1.schema.json").read_text(encoding="utf-8"))
START = datetime(2026, 12, 6, 3, 0, tzinfo=timezone.utc)  # 10:00 giờ VN: có ánh sáng
NO_RANDOM = FaultConfig(random_enabled=False, commands_enabled=True)


def make_sim(faults=NO_RANDOM, **overrides) -> Simulation:
    params = dict(greenhouses=1, zones_per_greenhouse=2, seed=7, start=START, boot_id="boot-test",
                  max_catch_up_s=None, faults=faults)
    params.update(overrides)
    return Simulation(CATALOG, **params)


def run(sim, seconds, step_s=1.0):
    out, end = [], sim.now + timedelta(seconds=seconds)
    while sim.now < end:
        out.extend(sim.advance(min(end, sim.now + timedelta(seconds=step_s))))
    return out


def inject(sim, **command):
    return sim.handle_command(CONTROL_NODE, json.dumps(command).encode(), sim.now)


def truths(out):
    return [o.json() for o in out if o.topic == GROUND_TRUTH_TOPIC]


def events_of(out, device_id):
    result = []
    for o in out:
        if "/sensor/" not in o.topic:
            continue
        try:
            doc = json.loads(o.payload)
        except ValueError:
            continue
        if doc.get("device_id") == device_id:
            result.append(doc)
    return result


class FaultConfigTest(unittest.TestCase):
    def test_env_defaults_overrides_and_validation(self):
        default = FaultConfig.from_env({}, run_id="r")
        self.assertEqual((default.random_enabled, default.commands_enabled, default.run_id), (False, True, "r"))
        self.assertEqual((default.spike_rate, default.duplicate_rate, default.late_rate, default.malformed_rate),
                         (0.001, 0.005, 0.01, 0.0005))
        on = FaultConfig.from_env({"SIM_FAULTS": "on", "SIM_RUN_ID": "demo", "SIM_FAULT_LATE_RATE": "0.1",
                                   "SIM_FAULT_COMMANDS": "false"}, run_id="r")
        self.assertEqual((on.random_enabled, on.commands_enabled, on.run_id, on.late_rate), (True, False, "demo", 0.1))
        with self.assertRaises(ValueError):
            FaultConfig.from_env({"SIM_FAULT_SPIKE_RATE": "-1"}, run_id="r")
        with self.assertRaises(ValueError):
            FaultConfig.from_env({"SIM_FAULT_SPIKE_RATE": "0.6", "SIM_FAULT_LATE_RATE": "0.6"}, run_id="r")

    def test_control_node_only_when_faults_active(self):
        self.assertNotIn(CONTROL_NODE, make_sim(faults=None).nodes)
        node = make_sim().nodes[CONTROL_NODE]
        self.assertEqual(node.command_topic, COMMAND_TOPIC)
        quiet = make_sim(faults=FaultConfig(random_enabled=True, commands_enabled=False)).nodes[CONTROL_NODE]
        self.assertIsNone(quiet.command_topic)


class PointFaultTest(unittest.TestCase):
    def setUp(self):
        self.sim = make_sim()
        run(self.sim, 10)

    def test_spike_in_range_and_extreme(self):
        inject(self.sim, fault="spike", greenhouse_id="gh01", zone_id="z1", sensor_type="temperature", extreme=False)
        out = run(self.sim, 6)
        gt = truths(out)[0]
        self.assertEqual((gt["fault"], gt["phase"], gt["trigger"], gt["expected"]), ("spike", "instant", "command",
                                                                                     ["zscore"]))
        sent = [e for e in events_of(out, "gh01-z1-temperature") if e["message_id"] == gt["message_ids"][0]][0]
        self.assertEqual(sent["value"], gt["details"]["sent_value"])
        self.assertAlmostEqual(abs(sent["value"] - gt["details"]["true_value"]), 5.0, places=1)
        inject(self.sim, fault="spike", greenhouse_id="gh01", zone_id="z1", sensor_type="temperature", extreme=True)
        gt = truths(run(self.sim, 6))[0]
        self.assertEqual(gt["expected"], ["out_of_range", "invalid:out_of_range"])
        self.assertTrue(gt["details"]["sent_value"] > 80 or gt["details"]["sent_value"] < -40)

    def test_duplicate_is_sent_again_with_same_bytes(self):
        inject(self.sim, fault="duplicate", greenhouse_id="gh01", zone_id="z2", sensor_type="humidity", delay_s=3)
        out = run(self.sim, 12)
        gt = truths(out)[0]
        copies = [o for o in out if b'"' + gt["message_ids"][0].encode() + b'"' in o.payload and "/sensor/" in o.topic]
        self.assertEqual(len(copies), 2)
        self.assertEqual(copies[0].payload, copies[1].payload)
        self.assertEqual(gt["expected"], ["dedup"])

    def test_late_record_is_held_and_keeps_event_time(self):
        inject(self.sim, fault="late", greenhouse_id="gh01", sensor_type="water_level", delay_s=150)
        out = run(self.sim, 12)
        self.assertFalse(truths(out))  # nhãn chỉ phát khi bản tin thật sự được gửi
        out = run(self.sim, 150)
        gt = truths(out)[0]
        self.assertEqual((gt["zone_id"], gt["expected"]), (None, ["late_beyond_watermark"]))
        later = events_of(out, "gh01-water_level")
        held = [e for e in later if e["message_id"] == gt["message_ids"][0]]
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0]["event_time"], gt["details"]["event_time"])
        self.assertLess(held[0]["event_time"], later[-1]["event_time"])  # tới sau bản mới hơn
        self.assertGreaterEqual(gt["emitted_at"], gt["details"]["release_at"])

    def test_held_messages_lost_on_restart_leave_no_label(self):
        inject(self.sim, fault="late", greenhouse_id="gh01", sensor_type="water_level", delay_s=150)
        inject(self.sim, fault="duplicate", greenhouse_id="gh01", zone_id="z1", sensor_type="co2", delay_s=60)
        out = run(self.sim, 20)  # cả hai đã đo, bản trễ và bản trùng còn chờ; "restart" ở đây: bỏ simulator
        self.assertFalse([g for g in truths(out) if g["fault"] in ("late", "duplicate")])

    def test_malformed_variants(self):
        for variant, check in (("truncated", None), ("missing_field", "value"), ("wrong_unit", "unit")):
            inject(self.sim, fault="malformed", greenhouse_id="gh01", zone_id="z1", sensor_type="co2", variant=variant)
            out = run(self.sim, 12)
            gt = truths(out)[0]
            raw = [o.payload for o in out if gt["message_ids"][0].encode() in o.payload and "/sensor/co2" in o.topic][0]
            if check is None:
                with self.assertRaises(ValueError):
                    json.loads(raw)
            elif check == "value":
                self.assertNotIn("value", json.loads(raw))
            else:
                self.assertEqual(json.loads(raw)["unit"], "ppb")
            self.assertEqual(gt["details"]["variant"], variant)


class EpisodeTest(unittest.TestCase):
    def test_stuck_freezes_value_and_lists_messages(self):
        sim = make_sim()
        run(sim, 5)
        start = truths(inject(sim, fault="stuck", greenhouse_id="gh01", zone_id="z1", sensor_type="humidity",
                              duration_s=120))
        # 2 phút ngắn hơn cửa sổ 10 phút của luật stuck_sensor: không kỳ vọng cảnh báo.
        self.assertEqual((start[0]["phase"], start[0]["end"], start[0]["expected"]), ("start", None, []))
        out = run(sim, 125)
        values = {e["value"] for e in events_of(out, "gh01-z1-humidity")[:-1]}
        self.assertEqual(len(values), 1)
        end = [g for g in truths(out) if g["phase"] == "end"][0]
        self.assertEqual(end["fault_id"], start[0]["fault_id"])
        self.assertEqual(end["details"]["samples"], len(end["message_ids"]))
        self.assertGreaterEqual(end["details"]["samples"], 23)
        after = events_of(run(sim, 60), "gh01-z1-humidity")
        self.assertGreater(len({e["value"] for e in after}), 1)  # hết lỗi: giá trị lại biến thiên
        # Mặc định 15 phút: đủ cho luật thấy một cửa sổ 10 phút đứng yên.
        default = truths(inject(sim, fault="stuck", greenhouse_id="gh01", zone_id="z2", sensor_type="co2"))[0]
        self.assertEqual((default["details"]["duration_s"], default["expected"]), (900.0, ["stuck_sensor"]))
        end = [g for g in truths(run(sim, 905, step_s=5)) if g["phase"] == "end"][0]
        self.assertEqual(end["expected"], ["stuck_sensor"])

    def test_dropout_silences_the_node(self):
        sim = make_sim()
        run(sim, 5)
        start = truths(inject(sim, fault="dropout", greenhouse_id="gh01", zone_id="z2", duration_s=100))[0]
        self.assertEqual(len(start["device_ids"]), 9)
        # Khoảng im lặng thật (bản cuối trước lỗi → bản đầu sau lỗi) so với stale_after_s của từng thiết bị.
        self.assertIn("gh01-z2-temperature", start["details"]["silent_expected"])
        end_at = sim.now + timedelta(seconds=100)
        for device in [d for d in sim.devices if d.node == "gh01/z2"]:
            gap = silence_gap_s(device.next_due, device.sensor.period_s, sim.now, end_at)
            self.assertGreaterEqual(gap, 100)
            self.assertEqual(device.device_id in start["details"]["silent_expected"],
                             gap > device.sensor.stale_after_s, device.device_id)
        out = run(sim, 99)
        self.assertFalse([o for o in out if o.node == "gh01/z2" and "/sensor/" in o.topic])
        self.assertTrue([o for o in out if o.node == "gh01/z1" and "/sensor/" in o.topic])
        end = [g for g in truths(run(sim, 3)) if g["phase"] == "end"][0]
        self.assertGreater(end["details"]["suppressed"], 50)
        self.assertTrue([o for o in run(sim, 5) if o.node == "gh01/z2" and "/sensor/" in o.topic])

    def test_pump_fault_on_local_zone_runs_pump_dry(self):
        sim = make_sim()
        run(sim, 5)
        zone = sim.model.zone("gh01", "z2")
        self.assertFalse(zone.pump_on)
        out = inject(sim, fault="pump_fault", greenhouse_id="gh01", zone_id="z2", duration_s=60)
        self.assertEqual([json.loads(o.payload)["state"] for o in out if o.topic.endswith("/pump/state")], ["on"])
        moisture = zone.soil_moisture
        out = run(sim, 30)
        flows = [e["value"] for e in events_of(out, "gh01-z2-water_flow")]
        self.assertTrue(zone.pump_on and flows and max(flows) == 0.0)
        self.assertLessEqual(zone.soil_moisture, moisture)  # không có nước thì không tưới
        out = run(sim, 32)
        self.assertEqual([json.loads(o.payload)["state"] for o in out if o.topic.endswith("/pump/state")
                          and o.node == "gh01/z2"], ["off"])
        end = [g for g in truths(out) if g["phase"] == "end"][0]
        self.assertEqual((end["fault"], end["expected"], end["details"]["pump_forced"]), ("pump_fault", ["pump_no_flow"],
                                                                                          True))

    def test_pump_fault_does_not_start_pump_during_manual_off_hold(self):
        sim = make_sim()
        off = {"command_id": "c-off", "greenhouse_id": "gh01", "zone_id": "z2", "action": "off",
               "issued_at": iso_utc(sim.now), "expires_at": iso_utc(sim.now + timedelta(minutes=1)),
               "actor": "user", "correlation_id": "c-off"}
        sim.handle_command("gh01/z2", json.dumps(off).encode(), sim.now)
        out = inject(sim, fault="pump_fault", greenhouse_id="gh01", zone_id="z2", duration_s=30)
        self.assertFalse([o for o in out if o.topic.endswith("/pump/state")])
        self.assertFalse(sim.model.zone("gh01", "z2").pump_on)
        self.assertEqual(truths(out)[0]["details"]["pump_forced"], False)

    def test_pump_fault_on_core_zone_never_starts_the_pump(self):
        sim = make_sim()
        out = inject(sim, fault="pump_fault", greenhouse_id="gh01", zone_id="z1", duration_s=30)
        self.assertFalse([o for o in out if o.topic.endswith("/pump/state")])
        self.assertFalse(sim.model.zone("gh01", "z1").pump_on)
        self.assertEqual(truths(out)[0]["details"]["remote_pump"], True)

    def test_leak_flows_while_pump_off(self):
        sim = make_sim()
        inject(sim, fault="leak", greenhouse_id="gh01", zone_id="z2", duration_s=40)
        flows = [e["value"] for e in events_of(run(sim, 30), "gh01-z2-water_flow")]
        self.assertTrue(flows and all(abs(f - LEAK_LPM) < 1.0 for f in flows[1:]))
        self.assertEqual(sim.model.zone("gh01", "z2").water_flow, LEAK_LPM)
        run(sim, 12)
        self.assertEqual(sim.model.zone("gh01", "z2").water_flow, 0.0)

    def test_duplicate_episode_command_is_ignored(self):
        sim = make_sim()
        self.assertTrue(truths(inject(sim, fault="leak", greenhouse_id="gh01", zone_id="z2", duration_s=40)))
        self.assertEqual(inject(sim, fault="leak", greenhouse_id="gh01", zone_id="z2", duration_s=40), [])


class CommandValidationTest(unittest.TestCase):
    def test_bad_commands_are_ignored(self):
        sim = make_sim()
        for bad in ({"fault": "flood", "greenhouse_id": "gh01"},
                    {"fault": "spike", "greenhouse_id": "gh09", "zone_id": "z1", "sensor_type": "co2"},
                    {"fault": "spike", "greenhouse_id": "gh01", "zone_id": "z9", "sensor_type": "co2"},
                    {"fault": "stuck", "greenhouse_id": "gh01", "zone_id": "z1"},
                    {"fault": "dropout", "greenhouse_id": "gh01", "zone_id": "z1", "duration_s": 0},
                    {"fault": "pump_fault", "greenhouse_id": "gh01", "zone_id": "_greenhouse"},
                    {"fault": "malformed", "greenhouse_id": "gh01", "zone_id": "z1", "sensor_type": "co2",
                     "variant": "garbled"}):
            self.assertEqual(inject(sim, **bad), [], bad)
        self.assertEqual(sim.handle_command(CONTROL_NODE, b"not json", sim.now), [])
        self.assertEqual(sim.faults.armed, {})
        self.assertEqual(sim.faults.episodes, {})

    def test_commands_can_be_disabled(self):
        sim = make_sim(faults=FaultConfig(random_enabled=True, commands_enabled=False))
        self.assertEqual(inject(sim, fault="leak", greenhouse_id="gh01", zone_id="z2"), [])


class RandomFaultTest(unittest.TestCase):
    HIGH = FaultConfig(random_enabled=True, spike_rate=0.02, duplicate_rate=0.02, late_rate=0.02,
                       malformed_rate=0.02, stuck_per_day=200, dropout_per_day=200, run_id="run-test")

    def test_same_seed_same_faults(self):
        first = [(g["fault"], g["phase"], g["start"], tuple(g["device_ids"]))
                 for g in truths(run(make_sim(faults=self.HIGH), 1800, step_s=5))]
        second = [(g["fault"], g["phase"], g["start"], tuple(g["device_ids"]))
                  for g in truths(run(make_sim(faults=self.HIGH), 1800, step_s=5))]
        self.assertEqual(first, second)
        kinds = {f for f, *_ in first}
        self.assertLessEqual({"spike", "duplicate", "late", "malformed", "stuck", "dropout"}, kinds)

    def test_fault_ids_unique_across_runs_with_same_seed(self):
        """Hai lượt cùng seed: cùng chuỗi lỗi nhưng fault_id khác nhau (trước ADR-0010 dãy fault_id lặp lại, nên nhãn của
        lượt sau trùng khóa với lượt trước)."""
        first = truths(run(make_sim(faults=self.HIGH, boot_id="boot-a"), 1800, step_s=5))
        second = truths(run(make_sim(faults=self.HIGH, boot_id="boot-b"), 1800, step_s=5))
        key = lambda g: (g["fault"], g["phase"], g["start"], tuple(g["device_ids"]))  # noqa: E731
        self.assertEqual([key(g) for g in first], [key(g) for g in second])
        ids_a = {g["fault_id"] for g in first}
        ids_b = {g["fault_id"] for g in second}
        self.assertFalse(ids_a & ids_b)
        # Trong một lượt: mỗi lỗi một fault_id (start và end của lỗi kéo dài dùng chung).
        self.assertEqual(len(ids_a), len({g["fault_id"] for g in first if g["phase"] in ("instant", "start")}))

    def test_point_faults_do_not_change_the_physics(self):
        point_only = FaultConfig(random_enabled=True, spike_rate=0.05, duplicate_rate=0.05, late_rate=0.05,
                                 malformed_rate=0.05, stuck_per_day=0, dropout_per_day=0)
        a, b = make_sim(faults=None), make_sim(faults=point_only)
        run(a, 900, step_s=5)
        out = run(b, 900, step_s=5)
        self.assertTrue(truths(out))
        for zone_id in ("z1", "z2"):
            za, zb = a.model.zone("gh01", zone_id), b.model.zone("gh01", zone_id)
            self.assertEqual((za.temperature, za.soil_moisture, za.co2), (zb.temperature, zb.soil_moisture, zb.co2))

    def test_no_faults_without_config(self):
        sim = make_sim(faults=None)
        out = run(sim, 600, step_s=5)
        self.assertFalse(truths(out))
        self.assertEqual(sim.stats["faults"], {})

    @unittest.skipIf(jsonschema is None, "cần jsonschema")
    def test_every_ground_truth_record_matches_the_contract(self):
        sim = make_sim(faults=self.HIGH)
        out = run(sim, 1800, step_s=5)
        out += inject(sim, fault="pump_fault", greenhouse_id="gh01", zone_id="z2", duration_s=30)
        out += inject(sim, fault="leak", greenhouse_id="gh01", zone_id="z1", duration_s=30)
        out += run(sim, 40)
        records = truths(out)
        validator = jsonschema.Draft202012Validator(GT_SCHEMA)
        for record in records:
            errors = list(validator.iter_errors(record))
            self.assertEqual(errors, [], record)
        self.assertEqual({r["run_id"] for r in records}, {"run-test"})
        starts = {r["fault_id"] for r in records if r["phase"] == "start"}
        ends = {r["fault_id"] for r in records if r["phase"] == "end"}
        self.assertTrue(ends and ends <= starts)


if __name__ == "__main__":
    unittest.main()
