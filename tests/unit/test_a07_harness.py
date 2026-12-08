import importlib.util
import json
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("a07_harness", ROOT / "scripts" / "a07_harness.py")
harness = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(harness)


class A07HarnessMathTest(unittest.TestCase):
    def test_lag_slope_exact_and_edge_cases(self):
        # y = 2.5 * t + 10
        points = [(0.0, 10.0), (10.0, 35.0), (20.0, 60.0), (30.0, 85.0)]
        self.assertAlmostEqual(harness.lag_slope(points), 2.5, places=6)

        # Flat lag -> 0 slope
        self.assertAlmostEqual(harness.lag_slope([(0.0, 5.0), (5.0, 5.0), (10.0, 5.0)]), 0.0, places=6)

        # Insufficient / degenerate points -> None
        self.assertIsNone(harness.lag_slope([]))
        self.assertIsNone(harness.lag_slope([(1.0, 2.0)]))
        self.assertIsNone(harness.lag_slope([(1.0, 2.0), (1.0, 5.0)]))

        # Filters out None / NaN
        mixed = [(0.0, 0.0), (10.0, None), (20.0, float("nan")), (10.0, 20.0)]
        self.assertAlmostEqual(harness.lag_slope(mixed), 2.0, places=6)

    def test_percentile_and_series_summary(self):
        self.assertIsNone(harness.percentile([], 0.95))
        values = list(range(1, 101))  # 1..100
        self.assertEqual(harness.percentile(values, 0.50), 50.0)
        self.assertEqual(harness.percentile(values, 0.95), 95.0)
        self.assertEqual(harness.percentile(values, 0.99), 99.0)
        summary = harness.summarize_series([10, None, 20, 30, 40])
        self.assertEqual(summary["count"], 4)
        self.assertEqual((summary["min"], summary["max"]), (10.0, 40.0))
        self.assertAlmostEqual(summary["mean"], 25.0)
        self.assertEqual(summary["p50"], 20.0)

    def test_p95_trend_detection(self):
        steady = harness.p95_trend([(0, 100), (10, 200), (20, 300), (30, 400)])
        self.assertTrue(steady["steadily_increasing"])
        noisy = harness.p95_trend([(0, 400), (10, 410), (20, 390), (30, 405)])
        self.assertFalse(noisy["steadily_increasing"])

    def test_e1_stability_verdict(self):
        stable = harness.evaluate_e1_stability(
            ingress_rate_s=1000.0,
            query_lag_points={
                "q5_serving": [(0, 0), (60, 10), (120, 0)],
                "q2_raw_cassandra": [(0, 2), (60, 4), (120, 3)],
            },
            p95_points=[(0, 5100), (60, 5050), (120, 5120)],
            restarts=0,
            oom_killed=0,
            nominal_rate_s=1000.0,
        )
        self.assertTrue(stable["stable"])
        self.assertFalse(stable["generator_limited"])

        # Lag growing at 10 msg/s when ingress is 1000 msg/s (limit is 5.0 msg/s = 0.5%)
        unstable_lag = harness.evaluate_e1_stability(
            ingress_rate_s=1000.0,
            query_lag_points={"q2_raw_cassandra": [(0, 0), (10, 100), (20, 200)]},
            p95_points=[(0, 5000), (10, 5000), (20, 5000)],
            nominal_rate_s=1200.0,
        )
        self.assertFalse(unstable_lag["stable"])
        self.assertTrue(unstable_lag["generator_limited"])
        self.assertTrue(any("q2_raw_cassandra" in reason for reason in unstable_lag["reasons"]))


class A07HarnessReportAndEnvTest(unittest.TestCase):
    def test_aggregate_fault_matrix_and_bench_steps(self):
        cases = [
            {"case": "F1", "status": "PASS", "sent_count": 1000, "missing_count": 0, "duplicate_count": 0},
            {"case": "F5", "status": "FAIL", "error": "timeout"},
            {"case": "F11", "status": "PASS", "sent_count": 1},
        ]
        matrix = harness.aggregate_fault_matrix(cases, run_id="r1", commit="abc123", volumes=[{"name": "v1", "size": "1MB"}])
        self.assertEqual(matrix["status"], "FAIL")
        self.assertEqual(matrix["counts"], {"PASS": 2, "FAIL": 1, "NOT_RUN": 0, "OTHER": 0})
        self.assertEqual(matrix["total_cases"], 3)

        bench = harness.aggregate_bench_e1_steps([
            {"ingress_rate_s": 102.0, "stable": True, "oom_killed": 0},
            {"ingress_rate_s": 505.0, "stable": True, "oom_killed": 0},
            {"ingress_rate_s": 980.0, "stable": False, "oom_killed": 0, "generator_limited": False},
        ])
        self.assertEqual(bench["max_stable_rate_s"], 505.0)
        self.assertFalse(bench["target_achieved"])
        self.assertFalse(bench["oom_hit"])

    def test_parse_docker_ps_json_formats(self):
        ndjson = '{"Service":"redis","State":"running"}\n{"Service":"kafka","State":"running"}\n'
        self.assertEqual(len(harness.parse_docker_ps_json(ndjson)), 2)
        arr = '[{"Service":"redis","State":"running"}]'
        self.assertEqual(len(harness.parse_docker_ps_json(arr)), 1)
        self.assertEqual(harness.parse_docker_ps_json(""), [])

    def test_wait_for_and_sample_series_deterministic(self):
        now = [0.0]
        calls = [0]

        def clock():
            return now[0]

        def sleeper(dt_s):
            now[0] += dt_s

        def pred():
            calls[0] += 1
            return "ok" if calls[0] >= 3 else None

        self.assertEqual(harness.wait_for("ready", pred, timeout_s=10, interval_s=1, clock=clock, sleeper=sleeper), "ok")
        with self.assertRaises(TimeoutError):
            harness.wait_for("never", lambda: False, timeout_s=2, interval_s=1, clock=clock, sleeper=sleeper)

        t0 = [0.0]
        samples = harness.sample_series(
            duration_s=5.0,
            interval_s=2.0,
            sampler=lambda elapsed: round(elapsed, 2),
            clock=lambda: t0[0],
            sleeper=lambda dt_s: t0.__setitem__(0, t0[0] + dt_s),
        )
        self.assertEqual(samples, [0.0, 2.0, 4.0, 5.0])

    def test_isolated_project_temp_env_and_redaction(self):
        proj = harness.IsolatedProject("fault", run_id="20261208-test", env_overrides={"SIM_FAULTS": "off"})
        with proj:
            env_path = proj.env_file
            self.assertTrue(env_path.exists())
            content = env_path.read_text(encoding="utf-8")
            self.assertIn("SIM_FAULTS=off", content)
            self.assertIn("JWT_SECRET=", content)
            self.assertNotIn("JWT_SECRET", proj.env)
            self.assertNotIn("COMPOSE_PROFILES", proj.env)
            self.assertIn("--project-name", proj.base_command())
            self.assertIn("greenhouse-fault-20261208-test", proj.base_command())
            with self.assertRaises(ValueError):
                proj.run("down", "-v")
            redacted = harness.redact_secrets(
                f"token={proj.secrets[0]} jwt=eyJhbGciOi.eyJzdWIiOi.sig123",
                proj.secrets,
            )
            self.assertNotIn(proj.secrets[0], redacted)
            self.assertIn("[REDACTED]", redacted)
            self.assertIn("[JWT]", redacted)
        self.assertFalse(env_path.exists())

    def test_capture_env_snapshot_no_docker(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "env.json"
            snap = harness.capture_env_snapshot("test-run", output_path=out, include_docker=False, root=ROOT)
            self.assertTrue(out.exists())
            loaded = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(loaded["run_id"], "test-run")
            self.assertEqual(len(loaded["commit"]), 40)
            self.assertGreater(loaded["host"]["nproc"], 0)
            self.assertNotIn("docker", snap)


if __name__ == "__main__":
    unittest.main()
