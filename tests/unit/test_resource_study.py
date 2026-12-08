import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("resource_study", ROOT / "scripts" / "resource_study.py")
rs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rs)


class ResourceStudyUnitTest(unittest.TestCase):
    def test_enrich_service_table_flags_over_80_percent(self):
        summary = {
            "services": {
                "cassandra": {
                    "samples": 10,
                    "cpu_percent_avg": 10.0,
                    "cpu_percent_max": 25.0,
                    "memory_bytes_avg": 1_500_000_000,
                    "memory_bytes_max": 1_900_000_000,
                    "rw_bytes_last": 1000,
                },
                "redis": {
                    "samples": 10,
                    "cpu_percent_avg": 1.0,
                    "cpu_percent_max": 2.0,
                    "memory_bytes_avg": 5_000_000,
                    "memory_bytes_max": 6_000_000,
                    "rw_bytes_last": 100,
                },
            }
        }
        limits = {
            "cassandra": {"memory_limit_bytes": 2 * 1024**3, "restart_count": 0, "oom_killed": False},
            "redis": {"memory_limit_bytes": None, "restart_count": 0, "oom_killed": False},
        }
        rows = {r["service"]: r for r in rs.enrich_service_table(summary, limits)}
        self.assertTrue(rows["cassandra"]["over_80_percent"])
        self.assertGreater(rows["cassandra"]["peak_percent_of_limit"], 80.0)
        self.assertIsNone(rows["redis"]["peak_percent_of_limit"])
        self.assertFalse(rows["redis"]["over_80_percent"])

    def test_summarize_metrics_samples(self):
        samples = [
            {
                "elapsed_s": 0.0,
                "http_status": 200,
                "ingest_rate_1m": 16.5,
                "processing_rate_1m": 30.0,
                "p50_latency_ms": 5000.0,
                "p95_latency_ms": 8000.0,
                "p95_ingest_latency_ms": 20.0,
                "queries": {"q5_serving": {"offsets_behind": 0}},
            },
            {
                "elapsed_s": 10.0,
                "http_status": 200,
                "ingest_rate_1m": 16.7,
                "processing_rate_1m": 32.0,
                "p50_latency_ms": 5200.0,
                "p95_latency_ms": 8100.0,
                "p95_ingest_latency_ms": 25.0,
                "queries": {"q5_serving": {"offsets_behind": 0}},
            },
        ]
        out = rs.summarize_metrics_samples(samples)
        self.assertEqual(out["samples_200"], 2)
        self.assertAlmostEqual(out["query_lag_slopes_s"]["q5_serving"], 0.0)
        self.assertEqual(out["p95_latency_ms"]["max"], 8100.0)


if __name__ == "__main__":
    unittest.main()
