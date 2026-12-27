"""Phần tính toán của scripts/bench_users.py (E6). Không gọi mạng, không cần aiohttp."""
import random
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.bench_users import (  # noqa: E402
    PAGE_WEIGHTS, batch_runs, parse_steps, pick_page, should_abort, summarize_pipeline, summarize_requests, timeline)


def row(endpoint, status, ms):
    return {"endpoint": endpoint, "status": status, "ok": status == 200, "ms": ms, "queue_ms": 1.0, "bytes": 10}


class BenchUsersTest(unittest.TestCase):
    def test_steps_must_grow_and_respect_the_cap(self):
        self.assertEqual(parse_steps("10, 50,200"), [10, 50, 200])
        for bad in ("", "0,10", "50,10", "10,201"):
            with self.assertRaises(ValueError, msg=bad):
                parse_steps(bad)
        self.assertEqual(parse_steps("500", max_users=500), [500])

    def test_page_mix_follows_weights(self):
        self.assertAlmostEqual(sum(PAGE_WEIGHTS.values()), 1.0)
        rng = random.Random(1)
        counts = Counter(pick_page(rng) for _ in range(20000))
        for page, weight in PAGE_WEIGHTS.items():
            self.assertAlmostEqual(counts[page] / 20000, weight, delta=0.02)

    def test_batch_runs_are_seen_when_computed_at_changes(self):
        old = {"batch_computed_at": "2026-12-27T03:22:43.549Z", "batch_last_event": "2026-12-27T03:14:57.833Z"}
        new = {"batch_computed_at": "2026-12-27T04:22:40.000Z", "batch_last_event": "2026-12-27T04:14:57.000Z"}
        t = 1798345380.0  # 2026-12-27T04:23:00Z
        samples = [{"t": t - 30, **old}, {"t": t - 25}, {"t": t - 15, "batch_computed_at": None}, {"t": t, **new}, {"t": t + 15, **new}]
        self.assertEqual(batch_runs(samples), [{"computed_at": new["batch_computed_at"], "last_event": new["batch_last_event"],
                                                "seen_at": t, "freshness_s": 483.0}])
        self.assertEqual(batch_runs(samples[:3]), [])  # lần đọc đầu chỉ là mốc so sánh

    def test_timeline_buckets_requests_and_pipeline_together(self):
        rows = [{**row("latest", 200, 100.0), "t": 0.0, "user_load": True}, {**row("latest", 502, 900.0), "t": 59.0, "user_load": True},
                {**row("_health", 200, 5.0), "t": 30.0, "user_load": False}, {**row("latest", 200, 300.0), "t": 61.0, "user_load": True}]
        samples = [{"t": 10.0, "status": "ok", "p95_latency_ms": 8000.0, "spark_lag_events": 0, "ingest_rate_1m": 16.0},
                   {"t": 70.0, "status": "ok", "p95_latency_ms": 9000.0, "spark_lag_events": 3, "ingest_rate_1m": 16.5}]
        first, second = timeline(rows, samples)
        self.assertEqual((first["requests"], first["error_rate"], first["api_p95_ms"], first["spark_p95_max_ms"]), (2, 0.5, 100.0, 8000.0))
        self.assertEqual((second["requests"], second["error_rate"], second["spark_lag_max"]), (1, 0.0, 3))
        self.assertEqual(timeline([], []), [])

    def test_abort_needs_enough_samples_and_a_real_error_rate(self):
        self.assertIsNone(should_abort([False] * 10, 0, 0.05))  # chưa đủ mẫu
        self.assertIsNone(should_abort([False] * 5 + [True] * 95, 0, 0.05))  # đúng 5%: chưa vượt
        self.assertIn("lỗi", should_abort([False] * 6 + [True] * 94, 0, 0.05))
        self.assertIsNone(should_abort([True] * 100, 2, 0.05))
        self.assertIn("pipeline", should_abort([], 3, 0.05))

    def test_errors_do_not_hide_in_latency(self):
        out = summarize_requests([row("zones", 200, 100), row("zones", 502, 15000), row("latest", "timeout", 30000),
                                  row("latest", 200, 50)], duration_s=2)
        self.assertEqual((out["all"]["requests"], out["all"]["rps"], out["all"]["error_rate"]), (4, 2.0, 0.5))
        self.assertEqual(out["all"]["errors_by_kind"], {"502": 1, "timeout": 1})
        self.assertEqual(out["all"]["latency_ms"]["max"], 100)  # chỉ request thành công
        self.assertEqual(out["by_endpoint"]["zones"]["error_rate"], 0.5)

    def test_pipeline_summary_ignores_stale_samples(self):
        out = summarize_pipeline([{"status": "ok", "p95_latency_ms": 7000.0, "spark_lag_events": 0},
                                  {"status": "stale", "p95_latency_ms": 99999.0}])
        self.assertEqual((out["samples"], out["samples_ok"], out["p95_latency_ms"]["max"]), (2, 1, 7000.0))
        self.assertEqual(out["spark_lag_events"]["max"], 0)


if __name__ == "__main__":
    unittest.main()
