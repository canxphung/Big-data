"""Unit test mở rộng nhà kính/zone động và tạm ngừng zone trong simulator."""
import json
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "simulator"))

from greenhouse_sim.catalog import load_catalog  # noqa: E402
from greenhouse_sim.faults import CONTROL_NODE, FaultConfig  # noqa: E402
from greenhouse_sim.simulation import Simulation  # noqa: E402

CATALOG = load_catalog(ROOT / "packages" / "contracts" / "sensor_catalog.json")
START = datetime(2026, 12, 23, 15, 0, 0, tzinfo=timezone.utc)


def make_sim(**overrides):
    params = dict(
        greenhouses=3,
        zones_per_greenhouse=4,
        seed=42,
        start=START,
        boot_id="boot-topo-test",
        max_catch_up_s=None,
        faults=FaultConfig(random_enabled=False, commands_enabled=False),
        topology_sync_enabled=True,
    )
    params.update(overrides)
    return Simulation(CATALOG, **params)


class SimulatorTopologySyncTest(unittest.TestCase):
    def test_control_node_registered_when_topology_sync_enabled_even_without_faults(self):
        sim = make_sim()
        self.assertIn(CONTROL_NODE, sim.nodes)
        self.assertEqual(len(sim.devices), 111)

    def test_add_zone_and_greenhouse_dynamically_emits_valid_events(self):
        sim = make_sim()
        payload = json.dumps({
            "version": 1,
            "greenhouses": [
                {"greenhouse_id": "gh01", "zones": [{"zone_id": "z5", "paused": False}]},
                {"greenhouse_id": "gh04", "zones": [{"zone_id": "z1", "paused": False}]},
            ],
        }).encode("utf-8")
        new_nodes, outs = sim.apply_topology_config(payload)
        self.assertEqual({n.key for n in new_nodes}, {"gh01/z5", "gh04/_greenhouse", "gh04/z1"})
        # 111 + 9 (gh01/z5) + 1 (gh04 water_level) + 9 (gh04/z1) = 130 streams
        self.assertEqual(len(sim.devices), 130)
        self.assertTrue(all(o.topic.endswith("/actuator/pump/state") and o.retain for o in outs))
        # Idempotent: nhận lại snapshot giống hệt không nhân đôi node/device
        new_nodes_again, outs_again = sim.apply_topology_config(payload)
        self.assertEqual((new_nodes_again, outs_again), ([], []))
        self.assertEqual(len(sim.devices), 130)

        emitted = sim.advance(START + timedelta(seconds=120))
        topics = {o.topic for o in emitted}
        self.assertIn("greenhouse/gh01/z5/sensor/temperature", topics)
        self.assertIn("greenhouse/gh04/z1/sensor/soil_moisture", topics)
        self.assertIn("greenhouse/gh04/_greenhouse/sensor/water_level", topics)

    def test_pause_stops_sensor_events_and_turns_off_running_pump_then_resume(self):
        sim = make_sim()
        sim.model.zone("gh01", "z2").pump_on = True
        pause_payload = json.dumps({
            "version": 1,
            "greenhouses": [{"greenhouse_id": "gh01", "zones": [{"zone_id": "z2", "paused": True}]}],
        }).encode("utf-8")
        _, outs = sim.apply_topology_config(pause_payload)
        self.assertIn("gh01/z2", sim.paused_zones)
        self.assertFalse(sim.model.zone("gh01", "z2").pump_on)
        self.assertTrue(any(o.node == "gh01/z2" and o.json()["state"] == "off" for o in outs))

        during_pause = sim.advance(START + timedelta(seconds=120))
        self.assertFalse(any(o.node == "gh01/z2" and "/sensor/" in o.topic for o in during_pause))
        self.assertTrue(any(o.node == "gh01/z1" and "/sensor/" in o.topic for o in during_pause))

        resume_payload = json.dumps({"version": 1, "greenhouses": []}).encode("utf-8")
        sim.apply_topology_config(resume_payload)
        self.assertEqual(sim.paused_zones, set())
        after_resume = sim.advance(sim.now + timedelta(seconds=120))
        self.assertTrue(any(o.node == "gh01/z2" and "/sensor/" in o.topic for o in after_resume))

    def test_invalid_topology_payload_is_ignored_safely(self):
        sim = make_sim()
        for bad in (
            b"{not json",
            json.dumps({"version": 2, "greenhouses": []}).encode(),
            json.dumps({"version": 1, "greenhouses": [{"greenhouse_id": "bad", "zones": []}]}).encode(),
            json.dumps({"version": 1, "greenhouses": [{"greenhouse_id": "gh01", "zones": [{"zone_id": "z0"}]}]}).encode(),
            json.dumps({"version": 1, "greenhouses": [{"greenhouse_id": "gh01", "zones": [{"zone_id": "z5", "paused": "yes"}]}]}).encode(),
        ):
            new_nodes, outs = sim.apply_topology_config(bad)
            self.assertEqual((new_nodes, outs), ([], []))
        self.assertEqual(len(sim.devices), 111)


if __name__ == "__main__":
    unittest.main()
