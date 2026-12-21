"""Unit test simulator (A02-01/A02-02): topology, schema, bất biến vật lý, bơm, tái lập.

Chạy: python3 -m unittest discover -s bigdata/tests -v   (không cần broker hay paho)
"""
import json
import pathlib
import statistics
import sys
import threading
import unittest
from collections import defaultdict
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "simulator"))

from greenhouse_sim.catalog import load_catalog  # noqa: E402
from greenhouse_sim.simulation import LOCAL_PUMP_OFF_ABOVE, Simulation, iso_utc  # noqa: E402
from greenhouse_sim.runner import run_realtime, utc_now  # noqa: E402
from greenhouse_sim.state_store import CommandStateStore  # noqa: E402
from greenhouse_sim.__main__ import profile_settings  # noqa: E402

CATALOG = load_catalog(ROOT / "packages" / "contracts" / "sensor_catalog.json")
SCHEMA = json.loads((ROOT / "packages" / "contracts" / "schemas" / "sensor_event.v1.schema.json").read_text())
LOCAL = timezone(timedelta(hours=7))
START = datetime(2026, 11, 2, 0, 0, tzinfo=LOCAL).astimezone(timezone.utc)  # 00:00 giờ VN


def make_sim(**overrides) -> Simulation:
    params = dict(greenhouses=1, zones_per_greenhouse=2, seed=7, start=START,
                  boot_id="boot-test", max_catch_up_s=None)
    params.update(overrides)
    return Simulation(CATALOG, **params)


def run(sim: Simulation, seconds: float, step_s: float = 60):
    out = []
    end = sim.now + timedelta(seconds=seconds)
    while sim.now < end:
        out.extend(sim.advance(min(end, sim.now + timedelta(seconds=step_s))))
    return out


def sensor_events(out):
    return [o.json() for o in out if "/sensor/" in o.topic]


def pump_states(out, node="gh01/z1"):
    return [o for o in out if o.node == node and o.topic.endswith("/actuator/pump/state")]


def pump_results(out, node="gh01/z1"):
    return [o for o in out if o.node == node and o.topic.endswith("/actuator/pump/result")]


def contract_schema(name):
    return json.loads((ROOT / "packages/contracts/schemas" / name).read_text(encoding="utf-8"))


def command(action="on", duration_s=600, now=START, **overrides):
    payload = {
        "command_id": "cmd-1", "greenhouse_id": "gh01", "zone_id": "z1", "action": action,
        "issued_at": iso_utc(now), "expires_at": iso_utc(now + timedelta(minutes=5)),
        "actor": "user", "correlation_id": "corr-1",
    }
    if action == "on":
        payload["duration_s"] = duration_s
    payload.update(overrides)
    return json.dumps(payload).encode()


class TopologyTest(unittest.TestCase):
    def test_timezone_comes_from_catalog(self):
        self.assertEqual(CATALOG.timezone, "Asia/Ho_Chi_Minh")
        self.assertEqual(CATALOG.utc_offset_hours(START), 7.0)

    def test_demo_topology_matches_catalog(self):
        sim = Simulation(CATALOG, CATALOG.greenhouses, CATALOG.zones_per_greenhouse, seed=1, start=START)
        self.assertEqual(len(sim.devices), 111)
        self.assertEqual(len(sim.devices), json.loads(
            (ROOT / "packages" / "contracts" / "sensor_catalog.json").read_text())["topology"]["streams"])
        rate = sum(1 / d.sensor.period_s for d in sim.devices)
        self.assertAlmostEqual(rate, 16.7, places=1)

    def test_profiles_and_publish_scale_keep_realtime_timestamps(self):
        self.assertEqual(profile_settings("dev", CATALOG),
                         {"greenhouses": 1, "zones": 1, "publish_scale": 1.0})
        self.assertEqual(profile_settings("medium", CATALOG),
                         {"greenhouses": 10, "zones": 8, "publish_scale": 5.0})
        self.assertEqual(profile_settings("load", CATALOG),
                         {"greenhouses": 50, "zones": 10, "publish_scale": 10.0})
        with self.assertRaises(ValueError):
            profile_settings("unknown", CATALOG)

        normal, fast = make_sim(), make_sim(publish_scale=5)
        normal_events = sensor_events(run(normal, 120, step_s=1))
        fast_events = sensor_events(run(fast, 120, step_s=1))
        self.assertGreater(len(fast_events), len(normal_events) * 4)
        self.assertLess(len(fast_events), len(normal_events) * 6)
        self.assertTrue(all(d.publish_period_s == d.sensor.period_s / 5 for d in fast.devices))
        self.assertTrue(all(event["event_time"] <= iso_utc(fast.now) for event in fast_events))
        with self.assertRaises(ValueError):
            make_sim(publish_scale=0)
        with self.assertRaises(ValueError):
            make_sim(publish_scale=float("nan"))

    def test_water_level_is_greenhouse_scope_and_every_zone_takes_commands(self):
        sim = make_sim()
        water = [d for d in sim.devices if d.sensor.sensor_type == "water_level"]
        self.assertEqual(len(water), 1)
        self.assertEqual(water[0].device_id, "gh01-water_level")
        self.assertIsNone(water[0].zone_id)
        self.assertEqual(water[0].topic, "greenhouse/gh01/_greenhouse/sensor/water_level")
        commanded = {key: node.command_topic for key, node in sim.nodes.items() if node.command_topic}
        self.assertEqual(commanded, {"gh01/z1": "greenhouse/gh01/z1/cmd/pump",
                                     "gh01/z2": "greenhouse/gh01/z2/cmd/pump"})
        self.assertEqual({key for key, pump in sim.pumps.items() if pump.remote}, {"gh01/z1"})
        only_primary = make_sim(local_zone_commands=False)
        self.assertEqual({key for key, node in only_primary.nodes.items() if node.command_topic}, {"gh01/z1"})


class DayRunTest(unittest.TestCase):
    """26 giờ mô phỏng, 1 nhà kính × 2 zone."""

    @classmethod
    def setUpClass(cls):
        cls.sim = make_sim()
        cls.events = sensor_events(run(cls.sim, 26 * 3600))

    def by(self, sensor_type, zone="z1"):
        return [e for e in self.events if e["sensor_type"] == sensor_type
                and (e["zone_id"] == zone or e["scope"] == "greenhouse")]

    @staticmethod
    def local_hour(event):
        return datetime.fromisoformat(event["event_time"].replace("Z", "+00:00")).astimezone(LOCAL).hour

    def test_events_validate_against_schema(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema not installed")
        validator = jsonschema.Draft202012Validator(SCHEMA)
        sample = self.events[:2000] + self.events[::97]
        for event in sample:
            errors = list(validator.iter_errors(event))
            self.assertEqual(errors, [], event)

    def test_values_within_valid_range_with_catalog_unit(self):
        for event in self.events:
            sensor = CATALOG.sensors[event["sensor_type"]]
            self.assertEqual(event["unit"], sensor.unit)
            self.assertGreaterEqual(event["value"], sensor.valid_min, event)
            self.assertLessEqual(event["value"], sensor.valid_max, event)

    def test_seq_contiguous_and_message_ids_unique(self):
        seqs = defaultdict(list)
        for event in self.events:
            seqs[event["device_id"]].append(event["seq"])
        self.assertEqual(len(seqs), 19)  # 2 zone × 9 + 1 water_level
        for device_id, values in seqs.items():
            self.assertEqual(values, list(range(len(values))), device_id)
        ids = [e["message_id"] for e in self.events]
        self.assertEqual(len(ids), len(set(ids)))

    def test_publish_interval_matches_catalog_period(self):
        times = defaultdict(list)
        for event in self.events:
            key = (event["device_id"], event["sensor_type"])
            times[key].append(datetime.fromisoformat(event["event_time"].replace("Z", "+00:00")))
        for (device_id, sensor_type), stamps in times.items():
            period = CATALOG.sensors[sensor_type].period_s
            gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
            self.assertAlmostEqual(statistics.mean(gaps), period, delta=0.1, msg=device_id)
            self.assertLessEqual(max(abs(g - period) for g in gaps), self.sim.max_step_s, device_id)

    def test_day_night_cycle_is_correlated(self):
        def mean(sensor_type, hours):
            return statistics.mean(e["value"] for e in self.by(sensor_type) if self.local_hour(e) in hours)

        night, noon = {1, 2, 3, 4}, {11, 12, 13}
        self.assertTrue(all(e["value"] == 0 for e in self.by("light") if self.local_hour(e) in night))
        self.assertGreater(mean("light", noon), 3000)
        self.assertGreater(mean("temperature", noon), mean("temperature", night) + 5)
        self.assertLess(mean("humidity", noon), mean("humidity", night) - 10)
        self.assertGreater(mean("co2", night), mean("co2", noon) + 150)
        # Đất trễ hơn và dao động ít hơn không khí.
        air_swing = mean("temperature", noon) - mean("temperature", night)
        soil_swing = mean("soil_temperature", noon) - mean("soil_temperature", night)
        self.assertLess(abs(soil_swing), air_swing * 0.6)

    def test_soil_dries_only_with_light_when_pump_off(self):
        soil = self.by("soil_moisture")
        first_night_end = iso_utc(START + timedelta(hours=5))
        night = [e["value"] for e in soil if e["event_time"] < first_night_end]
        # Ban đêm không bốc hơi: chỉ còn nhiễu đo (σ = 0,3), không có xu hướng giảm.
        self.assertLess(statistics.stdev(night), 0.5)
        self.assertLess(abs(statistics.mean(night[:100]) - statistics.mean(night[-100:])), 0.3)
        self.assertLess(soil[-1]["value"], soil[0]["value"] - 3)  # một ngày nắng làm đất khô đi
        self.assertTrue(all(e["value"] == 0 for e in self.by("water_flow")))


class ReproducibilityTest(unittest.TestCase):
    def test_same_seed_and_boot_reproduce_exact_payloads(self):
        a = run(make_sim(), 3600)
        b = run(make_sim(), 3600)
        self.assertEqual([o.payload for o in a], [o.payload for o in b])

    def test_new_boot_changes_ids_not_physics(self):
        a = sensor_events(run(make_sim(), 1800))
        b = sensor_events(run(make_sim(boot_id="boot-other"), 1800))
        self.assertEqual([e["value"] for e in a], [e["value"] for e in b])
        self.assertTrue(set(e["message_id"] for e in a).isdisjoint(e["message_id"] for e in b))


class PumpTest(unittest.TestCase):
    def test_remote_command_irrigates_then_turns_off_after_duration(self):
        sim = make_sim()
        run(sim, 600)
        zone, greenhouse = sim.model.zone("gh01", "z1"), sim.model.greenhouses["gh01"]
        moisture_before, tank_before = zone.soil_moisture, greenhouse.tank_liters

        acks = sim.handle_command("gh01/z1", command(duration_s=600, now=sim.now), sim.now)
        self.assertEqual([(a.json()["result"], a.json()["command_id"], a.retain) for a in pump_results(acks)],
                         [("applied", "cmd-1", False)])
        self.assertEqual([(a.json()["state"], a.json()["command_id"], a.retain) for a in pump_states(acks)],
                         [("on", "cmd-1", True)])
        self.assertEqual(acks[0].topic, "greenhouse/gh01/z1/actuator/pump/result")  # result trước state

        during = run(sim, 540)
        flows = [e["value"] for e in sensor_events(during)
                 if e["sensor_type"] == "water_flow" and e["zone_id"] == "z1"]
        self.assertGreater(statistics.mean(flows[1:]), 7.0)
        self.assertGreater(zone.soil_moisture - moisture_before, 10.0)
        self.assertLess(greenhouse.tank_liters, tank_before - 60)
        self.assertEqual(pump_states(during), [])

        after = run(sim, 120)
        states = [(o.json()["state"], o.json()["command_id"], o.retain) for o in pump_states(after)]
        self.assertEqual(states, [("off", "cmd-1", True)])
        self.assertFalse(zone.pump_on)

    def test_duplicate_command_resends_same_result_without_restarting_timer(self):
        sim = make_sim()
        first = pump_results(sim.handle_command("gh01/z1", command(duration_s=120), START))
        run(sim, 60)
        again = sim.handle_command("gh01/z1", command(duration_s=120), sim.now)
        self.assertEqual([a.payload for a in again], [first[0].payload])  # đúng bản cũ, kể cả event_time/seq
        self.assertEqual(pump_states(again), [])
        out = run(sim, 62, step_s=2)
        self.assertEqual([o.json()["state"] for o in pump_states(out)], ["off"])

    def test_expired_and_invalid_commands_get_result_and_leave_state_alone(self):
        sim = make_sim()
        cases = {
            "expired": command(command_id="c-exp", expires_at=iso_utc(START - timedelta(seconds=1))),
            "wrong-zone": command(command_id="c-zone", zone_id="z2"),
            "bad-duration": command(command_id="c-dur", duration_s=0),
            "bad-action": command(command_id="c-act", action="toggle"),
            "naive-time": command(command_id="c-time", expires_at="2026-11-02T00:05:00"),
            "missing": json.dumps({"command_id": "c-miss", "action": "on"}).encode(),
        }
        expected = {"expired": ("expired", None), "wrong-zone": ("rejected", "scope_mismatch"),
                    "bad-duration": ("rejected", "invalid_duration"), "bad-action": ("rejected", "invalid_action"),
                    "naive-time": ("rejected", "invalid_timestamp"), "missing": ("rejected", "missing_field")}
        for name, raw in cases.items():
            acks = sim.handle_command("gh01/z1", raw, START)
            self.assertEqual(pump_states(acks), [], name)  # topic state (retained) không bị đè
            self.assertEqual([(a.json()["result"], a.json()["reason"], a.retain) for a in acks],
                             [expected[name] + (False,)], name)
        self.assertEqual(sim.handle_command("gh01/z1", b"{not json", START), [])
        self.assertFalse(sim.model.zone("gh01", "z1").pump_on)

    def test_command_advances_model_to_receipt_time_first(self):
        sim = make_sim()
        later = START + timedelta(seconds=10)
        out = sim.handle_command("gh01/z1", command(now=later), later)
        self.assertEqual(sim.now, later)
        self.assertTrue(any("/sensor/" in o.topic for o in out))  # bản tin tới hạn trong 10 s
        self.assertEqual(out[-1].json()["state"], "on")
        self.assertEqual(out[-1].json()["event_time"], iso_utc(later))

    def test_command_to_zone_that_takes_no_commands_is_rejected(self):
        sim = make_sim(local_zone_commands=False)
        acks = sim.handle_command("gh01/z2", command(zone_id="z2"), START)
        self.assertEqual([(a.json()["result"], a.json()["reason"]) for a in acks], [("rejected", "local_controller")])

    def test_pump_messages_match_schemas_and_share_seq(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema chưa cài")
        sim = make_sim()
        out = list(sim.initial_messages())
        out += sim.handle_command("gh01/z1", command(command_id="c-1", duration_s=60), START)
        out += sim.handle_command("gh01/z1", command(command_id="c-2", duration_s=0), START)
        out += run(sim, 120, step_s=2)
        out += sim.handle_command("gh01/z1", command(command_id="c-3", action="off", now=sim.now), sim.now)
        states, results = pump_states(out), pump_results(out)
        self.assertEqual([r.json()["result"] for r in results], ["applied", "rejected", "applied"])
        for name, messages in (("pump_state.v1.schema.json", states), ("pump_command_result.v1.schema.json", results)):
            validator = jsonschema.Draft202012Validator(contract_schema(name))
            for message in messages:
                self.assertEqual([e.message for e in validator.iter_errors(message.json())], [], message.payload)
        seqs = [m.json()["seq"] for m in out if m.node == "gh01/z1" and "/actuator/pump/" in m.topic]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(seqs), len(set(seqs)))

    def test_local_controller_has_hysteresis(self):
        sim = make_sim()
        zone = sim.model.zone("gh01", "z2")
        zone.soil_moisture = 25.0
        on = pump_states(sim.advance(START + timedelta(seconds=2)), node="gh01/z2")
        self.assertEqual([(o.json()["state"], o.json()["command_id"], o.retain) for o in on], [("on", None, True)])
        zone.soil_moisture = 45.0
        self.assertEqual(pump_states(sim.advance(START + timedelta(seconds=4)), node="gh01/z2"), [])
        zone.soil_moisture = 61.0
        off = pump_states(sim.advance(START + timedelta(seconds=6)), node="gh01/z2")
        self.assertEqual([o.json()["state"] for o in off], ["off"])

    def test_local_zone_follows_on_command_then_resumes_its_controller(self):
        sim = make_sim()
        zone = sim.model.zone("gh01", "z2")
        zone.soil_moisture = 59.0
        out = sim.handle_command("gh01/z2", command(zone_id="z2", duration_s=600), START)
        self.assertEqual([(a.json()["result"], a.topic) for a in pump_results(out, node="gh01/z2")],
                         [("applied", "greenhouse/gh01/z2/actuator/pump/result")])
        self.assertEqual([(o.json()["state"], o.json()["command_id"]) for o in pump_states(out, node="gh01/z2")],
                         [("on", "cmd-1")])
        during = run(sim, 590, step_s=10)
        self.assertGreater(zone.soil_moisture, LOCAL_PUMP_OFF_ABOVE)  # bộ tự tưới đã muốn tắt, nhưng lệnh đang giữ
        self.assertEqual(pump_states(during, node="gh01/z2"), [])
        self.assertTrue(zone.pump_on)
        after = run(sim, 20, step_s=10)
        self.assertEqual([(o.json()["state"], o.json()["command_id"]) for o in pump_states(after, node="gh01/z2")],
                         [("off", "cmd-1")])
        self.assertIsNone(sim.pumps["gh01/z2"].hold_until)
        zone.soil_moisture = 25.0  # hết lệnh: bộ tự tưới chạy lại
        resumed = pump_states(run(sim, 10, step_s=10), node="gh01/z2")
        self.assertEqual([(o.json()["state"], o.json()["command_id"]) for o in resumed], [("on", None)])

    def test_manual_off_on_local_zone_holds_its_controller(self):
        sim = make_sim(manual_off_hold_s=120)
        zone = sim.model.zone("gh01", "z2")
        zone.soil_moisture = 25.0
        self.assertEqual([o.json()["state"] for o in pump_states(sim.advance(START + timedelta(seconds=2)),
                                                                 node="gh01/z2")], ["on"])  # tự tưới bật
        now = sim.now
        out = sim.handle_command("gh01/z2", command(action="off", zone_id="z2", now=now), now)
        self.assertEqual([(o.json()["state"], o.json()["command_id"]) for o in pump_states(out, node="gh01/z2")],
                         [("off", "cmd-1")])
        zone.soil_moisture = 25.0
        self.assertEqual(pump_states(run(sim, 110, step_s=10), node="gh01/z2"), [])  # đất còn khô vẫn không bật
        self.assertFalse(zone.pump_on)
        resumed = pump_states(run(sim, 20, step_s=10), node="gh01/z2")
        self.assertEqual([(o.json()["state"], o.json()["command_id"]) for o in resumed], [("on", None)])

    def test_off_from_schedule_or_auto_does_not_hold_local_zone(self):
        for actor in ("schedule", "auto"):
            sim = make_sim()
            zone = sim.model.zone("gh01", "z2")
            zone.soil_moisture = 25.0
            out = sim.handle_command("gh01/z2", command(action="off", zone_id="z2", actor=actor), START)
            self.assertEqual([o.json()["state"] for o in pump_states(out, node="gh01/z2")], ["off"], actor)
            self.assertIsNone(sim.pumps["gh01/z2"].hold_until, actor)
            resumed = pump_states(run(sim, 2, step_s=2), node="gh01/z2")
            self.assertEqual([o.json()["state"] for o in resumed], ["on"], actor)

    def test_primary_zone_never_waters_by_itself(self):
        sim = make_sim()
        sim.model.zone("gh01", "z1").soil_moisture = 20.0
        sim.handle_command("gh01/z1", command(action="off"), START)
        self.assertEqual(pump_states(run(sim, 3600), node="gh01/z1"), [])
        self.assertIsNone(sim.pumps["gh01/z1"].hold_until)
        with self.assertRaises(ValueError):
            make_sim(manual_off_hold_s=-1)

    def test_empty_tank_gives_no_flow_while_pump_on(self):
        sim = make_sim(auto_refill=False)
        sim.model.greenhouses["gh01"].tank_liters = 20.0
        sim.model.zone("gh01", "z1").pump_on = True  # bơm chạy không có lệnh hết hạn
        out = run(sim, 300)
        self.assertEqual(sim.model.greenhouses["gh01"].tank_liters, 0.0)
        last_flows = [e["value"] for e in sensor_events(out)
                      if e["sensor_type"] == "water_flow" and e["zone_id"] == "z1"][-10:]
        self.assertEqual(last_flows, [0.0] * 10)

    def test_tank_refills_when_low(self):
        sim = make_sim()
        sim.model.greenhouses["gh01"].tank_liters = 50.0
        run(sim, 120)
        self.assertGreater(sim.model.greenhouses["gh01"].tank_liters, 150.0)


class CatchUpTest(unittest.TestCase):
    def test_long_gap_only_replays_bounded_window(self):
        sim = make_sim(max_catch_up_s=60)
        out = sensor_events(sim.advance(START + timedelta(hours=1)))
        flows = [e for e in out if e["device_id"] == "gh01-z1-water_flow"]
        self.assertLessEqual(len(flows), 31)  # ~60 s / 2 s, không phải 1.800 mẫu
        self.assertEqual([e["seq"] for e in flows], list(range(len(flows))))


class DurableDedupTest(unittest.TestCase):
    """Chống trùng lệnh và timer bơm qua restart (A02-05)."""

    def restart(self, sim, at, boot_id="boot-2"):
        snapshot = json.loads(json.dumps(sim.command_snapshot()))  # như qua file
        fresh = make_sim(start=at, boot_id=boot_id)
        self.assertEqual(fresh.restore_commands(snapshot), 2)  # gh01/z1 và gh01/z2
        return fresh

    def test_resend_after_restart_gets_original_result_and_timer_keeps_deadline(self):
        sim = make_sim()
        first = pump_results(sim.handle_command("gh01/z1", command(command_id="c-1", duration_s=600), START))
        later = START + timedelta(seconds=60)
        sim2 = self.restart(sim, later)
        boot = pump_states(sim2.initial_messages())
        self.assertEqual([(o.json()["state"], o.json()["command_id"]) for o in boot], [("on", "c-1")])
        again = sim2.handle_command("gh01/z1", command(command_id="c-1", duration_s=600), later)
        self.assertEqual([o.payload for o in again], [first[0].payload])  # nguyên văn, kể cả boot_id cũ
        self.assertEqual(sim2.pumps["gh01/z1"].off_at, START + timedelta(seconds=600))  # không khởi động lại timer
        self.assertTrue(sim2.model.zone("gh01", "z1").pump_on)
        off = pump_states(run(sim2, 545, step_s=5))
        self.assertEqual([o.json()["state"] for o in off], ["off"])

    def test_restart_after_deadline_leaves_pump_off(self):
        sim = make_sim()
        first = pump_results(sim.handle_command("gh01/z1", command(command_id="c-1", duration_s=60), START))
        sim2 = self.restart(sim, START + timedelta(seconds=120))
        self.assertEqual([o.json()["state"] for o in pump_states(sim2.initial_messages())], ["off"])
        again = sim2.handle_command("gh01/z1", command(command_id="c-1", duration_s=60), sim2.now)
        self.assertEqual([o.payload for o in again], [first[0].payload])
        self.assertFalse(sim2.model.zone("gh01", "z1").pump_on)

    def test_snapshot_only_covers_pumps_that_take_commands(self):
        self.assertEqual(set(make_sim().command_snapshot()["pumps"]), {"gh01/z1", "gh01/z2"})
        snapshot = make_sim(local_zone_commands=False).command_snapshot()
        self.assertEqual(set(snapshot["pumps"]), {"gh01/z1"})
        snapshot["pumps"]["gh01/z2"] = {"seen": [], "command_id": "x", "off_at": "2099-01-01T00:00:00Z"}
        snapshot["pumps"]["gh09/z9"] = {"seen": []}
        fresh = make_sim(local_zone_commands=False)
        self.assertEqual(fresh.restore_commands(snapshot), 1)
        self.assertFalse(fresh.model.zone("gh01", "z2").pump_on)  # zone không nhận lệnh không bị bật từ file

    def test_restart_keeps_manual_off_hold_of_local_zone(self):
        sim = make_sim()
        sim.model.zone("gh01", "z2").soil_moisture = 25.0
        sim.handle_command("gh01/z2", command(command_id="c-off", action="off", zone_id="z2"), START)
        sim2 = self.restart(sim, START + timedelta(seconds=300))
        sim2.model.zone("gh01", "z2").soil_moisture = 25.0
        self.assertEqual(sim2.pumps["gh01/z2"].hold_until, START + timedelta(seconds=900))
        self.assertEqual(pump_states(run(sim2, 590, step_s=10), node="gh01/z2"), [])
        on = pump_states(run(sim2, 20, step_s=10), node="gh01/z2")
        self.assertEqual([(o.json()["state"], o.json()["command_id"]) for o in on], [("on", None)])

    def test_dirty_flag_tracks_command_state(self):
        sim = make_sim()
        self.assertFalse(sim.take_command_state_dirty())
        sim.handle_command("gh01/z1", command(command_id="c-1", duration_s=10), START)
        self.assertTrue(sim.take_command_state_dirty())
        self.assertFalse(sim.take_command_state_dirty())
        run(sim, 5, step_s=1)
        self.assertFalse(sim.take_command_state_dirty())
        run(sim, 10, step_s=1)  # timer tự tắt
        self.assertTrue(sim.take_command_state_dirty())

    def test_store_round_trip_and_corrupt_file_is_kept_aside(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            store = CommandStateStore(pathlib.Path(tmp) / "state" / "sim.json")
            self.assertIsNone(store.load())
            sim = make_sim()
            sim.handle_command("gh01/z1", command(command_id="c-1"), START)
            store.save(sim.command_snapshot())
            self.assertEqual(store.load(), json.loads(json.dumps(sim.command_snapshot())))
            self.assertEqual(sorted(p.name for p in store.path.parent.iterdir()), ["sim.json"])  # không sót file tạm
            for broken in ("{not json", json.dumps({"version": 99, "pumps": {}})):
                store.path.write_text(broken)
                with self.assertLogs("greenhouse_sim.state_store", "ERROR"):
                    self.assertIsNone(store.load())
                self.assertTrue(store.path.with_name("sim.json.corrupt").is_file())
                self.assertFalse(store.path.exists())


class RecordingPublisher:
    def __init__(self, events, raw_command):
        self.events, self.raw_command = events, raw_command
        self.published = self.dropped = 0

    def start(self, nodes, on_command):
        on_command("gh01/z1", self.raw_command, lambda: self.events.append("ack"))

    def publish(self, out):
        if "/actuator/pump/" in out.topic:
            self.events.append("publish " + out.topic.rsplit("/", 1)[1])

    def stop(self):
        pass


class RecordingStore:
    def __init__(self, events, fail=False):
        self.events, self.fail = events, fail

    def save(self, snapshot):
        if self.fail:
            raise OSError("disk full")
        self.events.append("save")


class RunnerOrderTest(unittest.TestCase):
    def setUp(self):
        self.now = utc_now()
        self.sim = make_sim(start=self.now, max_catch_up_s=60)
        self.raw = command(command_id="c-run", duration_s=30, now=self.now)

    def test_saves_before_publishing_and_acks_last(self):
        events = []
        run_realtime(self.sim, RecordingPublisher(events, self.raw), threading.Event(), duration_s=0,
                     store=RecordingStore(events))
        first_save = events.index("save")
        self.assertEqual(set(events[:first_save]), {"publish state"})  # state lúc khởi động
        self.assertEqual(events[first_save:first_save + 4], ["save", "publish result", "publish state", "ack"])

    def test_no_ack_when_state_cannot_be_saved(self):
        events = []
        with self.assertRaises(OSError):
            run_realtime(self.sim, RecordingPublisher(events, self.raw), threading.Event(), duration_s=0,
                         store=RecordingStore(events, fail=True))
        self.assertNotIn("ack", events)
        self.assertNotIn("publish result", events)


if __name__ == "__main__":
    unittest.main()
