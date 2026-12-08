import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.bench import (  # noqa: E402
    bytes_per_record,
    compute_nominal_rate,
    compute_served_latency_ms,
    default_e1_steps,
    parse_e1_step_spec,
    parse_experiments,
    parse_hdfs_du,
    parse_kafka_log_dirs,
    parse_nodetool_tablestats,
    parse_simulator_stats,
    should_stop_e1,
    summarize_latest_polls,
)


class BenchHelpersTest(unittest.TestCase):
    def test_nominal_rate_matches_demo_and_e1_targets(self):
        self.assertAlmostEqual(compute_nominal_rate(3, 4, 1), 16.7, places=1)
        steps = default_e1_steps()
        self.assertEqual([s.label for s in steps], ["r100", "r500", "r1000", "r2000", "r5000"])
        self.assertAlmostEqual(steps[0].nominal_rate_s, 99.6, places=1)
        self.assertAlmostEqual(steps[-1].nominal_rate_s, 4980.0, places=1)
        parsed = parse_e1_step_spec("15:6:4")
        self.assertEqual((parsed.greenhouses, parsed.zones, parsed.time_scale), (15, 6, 4))

    def test_parse_kafka_hdfs_cassandra_and_bytes_per_record(self):
        kafka_out = (
            "Querying brokers\n"
            '{"brokers":[{"broker":1,"logDirs":[{"partitions":['
            '{"partition":"iot.sensor.raw-0","size":1000},'
            '{"partition":"iot.sensor.raw-1","size":2000},'
            '{"partition":"backfill.bf-1d.sensor.raw-0","size":9999}'
            ']}]}]}\n'
        )
        k = parse_kafka_log_dirs(kafka_out)
        self.assertEqual(k["by_topic_bytes"]["iot.sensor.raw"], 3000)
        self.assertEqual(k["total_bytes"], 12999)

        du = parse_hdfs_du("1024  1024  /iot/bronze/sensor_readings/date=2026-12-06\n512 512 /iot/silver/sensor_readings/date=2026-12-06\n")
        self.assertEqual(du["/iot/bronze/sensor_readings/date=2026-12-06"]["logical_bytes"], 1024)

        ts = parse_nodetool_tablestats("SSTable count: 5\nSpace used (live): 167277102\nSpace used (total): 167277102\nSSTable Compression Ratio: 0.3617\n")
        self.assertEqual(ts["space_used_live_bytes"], 167277102)
        self.assertEqual(bytes_per_record(1000, 250), 4.0)
        self.assertIsNone(bytes_per_record(1000, 0))

    def test_served_latency_and_latest_poll_dedup(self):
        lat = compute_served_latency_ms("2026-12-08T10:00:00.000Z", "2026-12-08T10:00:02.500Z")
        self.assertEqual(lat, 2500.0)
        polls = [
            {
                "http_status": 200,
                "readings": {
                    "temperature": {"event_time": "2026-12-08T10:00:00.000Z", "served_at": "2026-12-08T10:00:02.500Z", "age_s": 3.0},
                    "humidity": {"event_time": "2026-12-08T10:00:00.000Z", "served_at": "2026-12-08T10:00:03.000Z", "age_s": 3.0},
                },
            },
            {
                "http_status": 200,
                "readings": {
                    "temperature": {"event_time": "2026-12-08T10:00:00.000Z", "served_at": "2026-12-08T10:00:02.500Z", "age_s": 4.0},
                },
            },
        ]
        summary = summarize_latest_polls(polls)
        self.assertEqual(summary["served_minus_event_unique_ms"]["count"], 2)
        self.assertEqual(summary["served_minus_event_all_polls_ms"]["count"], 3)
        self.assertEqual(summary["client_poll_age_ms"]["max"], 4000.0)

    def test_e1_stopping_rules_and_simulator_stats(self):
        self.assertEqual(should_stop_e1([{"label": "r100", "stable": True, "oom_killed": 0, "generator_limited": False}]), (False, None))
        stop_oom, _ = should_stop_e1([{"label": "r2000", "stable": False, "oom_killed": 1, "generator_limited": False}])
        self.assertTrue(stop_oom)
        stop_gen, _ = should_stop_e1([{"label": "r5000", "stable": False, "oom_killed": 0, "generator_limited": True}])
        self.assertTrue(stop_gen)
        stop_2, _ = should_stop_e1([
            {"label": "r1000", "stable": False, "oom_killed": 0, "generator_limited": False},
            {"label": "r2000", "stable": False, "oom_killed": 0, "generator_limited": False},
        ])
        self.assertTrue(stop_2)

        logs = "bench-sim-1 | 2026-12-08 10:34:27,822 INFO greenhouse_sim.runner: stats {'sensor_events': 5979, 'pump_states': 18} published=5997 dropped=0\n"
        parsed = parse_simulator_stats(logs)
        self.assertEqual(parsed[0]["sensor_events"], 5979)
        self.assertEqual(parsed[0]["dropped"], 0)
        self.assertIsNotNone(parsed[0]["epoch_s"])
        from scripts.measure_resources import byte_count
        self.assertEqual(byte_count(" 1e+03kB"), 1000000)
        self.assertEqual(parse_experiments("e4,e1"), ["E4", "E1"])


if __name__ == "__main__":
    unittest.main()
