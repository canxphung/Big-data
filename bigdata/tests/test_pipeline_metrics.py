"""Metrics pipeline (A03-07) và lịch B1 (ADR-0005): phần Python thuần, không cần Spark/Redis."""
import json
import pathlib
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

from batch.daily_stats import DAILY_STATS_COLUMNS, coverage, day_window, parse_day, topology_keys, utc_days  # noqa: E402
from batch.scheduler import Plan  # noqa: E402
from streaming.pipeline_metrics import KEY, PipelineMetrics, iso, percentile  # noqa: E402

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
REDIS_KEYS = json.loads((ROOT / "packages/contracts/redis_keys.json").read_text(encoding="utf-8"))
T0 = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc).timestamp()


def progress(t, batch, rows, duration_ms=200, behind=None, state=None, dropped=0, watermark=None, processed=None):
    p = {"timestamp": iso(t), "batchId": batch, "numInputRows": rows,
         "processedRowsPerSecond": processed if processed is not None else (rows / (duration_ms / 1000) if rows else 0.0),
         "durationMs": {"triggerExecution": duration_ms},
         "sources": [{"metrics": {"maxOffsetsBehindLatest": str(behind)}}] if behind is not None else [{}]}
    if state is not None:
        p["stateOperators"] = [{"numRowsTotal": state, "numRowsDroppedByWatermark": dropped}]
        p["eventTime"] = {"watermark": watermark or "1970-01-01T00:00:00.000Z"}
    return p


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class PipelineMetricsTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(T0)
        self.metrics = PipelineMetrics(window_s=60, clock=self.clock)
        self.clock.t = T0 + 300  # ứng dụng đã chạy 5 phút: cửa sổ đủ 60 s

    def test_rates_use_serving_query_only_and_window(self):
        now = self.clock.t
        q5 = [progress(now - 90, 1, 1000)] + [progress(now - 55 + 5 * i, 2 + i, 84, behind=0) for i in range(12)]
        q2 = [progress(now - 55 + 5 * i, 10 + i, 84, behind=3) for i in range(12)]
        q3 = [progress(now - 30, 7, 400, state=1200, dropped=2, watermark="2026-12-05T10:03:00.000Z"),
              progress(now - 5, 8, 420, state=1250, dropped=1, watermark="2026-12-05T10:04:00.000Z")]
        snap = self.metrics.snapshot({"q5_serving": q5, "q2_raw_cassandra": q2, "q3_agg_1m": q3}, now)
        self.assertEqual(snap["ingest_rate_1m"], round(84 * 12 / 60, 3))  # batch 90 s trước nằm ngoài cửa sổ
        self.assertEqual(snap["processing_rate_1m"], round(84 * 12 / (0.2 * 12), 3))
        self.assertEqual(snap["spark_lag_events"], 3)
        by_name = {q["name"]: q for q in snap["queries"]}
        self.assertEqual((by_name["q3_agg_1m"]["state_rows"], by_name["q3_agg_1m"]["dropped_late_1m"]), (1250, 3))
        self.assertEqual(by_name["q3_agg_1m"]["watermark"], "2026-12-05T10:04:00.000Z")
        self.assertIsNone(by_name["q5_serving"]["state_rows"])
        self.assertIsNone(by_name["q5_serving"]["dropped_late_1m"])
        self.assertEqual(by_name["q5_serving"]["batch_id"], 13)
        self.assertFalse(any(k.startswith("_") for q in snap["queries"] for k in q))

    def test_idle_batches_and_unset_watermark(self):
        now = self.clock.t
        snap = self.metrics.snapshot({"q5_serving": [progress(now - 40, 1, 50), progress(now - 5, 2, 0)],
                                      "q3_agg_1m": [progress(now - 5, 3, 0, state=0)]}, now)
        q5 = snap["queries"][0]
        self.assertEqual(q5["processing_rate"], 250.0)  # của batch có dữ liệu gần nhất, không phải batch rỗng
        self.assertIsNone(snap["queries"][1]["watermark"])
        self.assertIsNone(snap["spark_lag_events"])

    def test_latency_percentiles_and_totals(self):
        now = self.clock.t
        old = now - 120
        self.metrics.record_q5_batch(old, [(int((old - 100) * 1000), None)], 1, 0)  # rơi khỏi cửa sổ
        events = [(int(now * 1000) - lag, int(now * 1000) - lag + 20) for lag in range(100, 10100, 100)]  # 100 mẫu
        self.metrics.record_q5_batch(now, events + [(None, None)], 110, 9)
        snap = self.metrics.snapshot({}, now)
        self.assertEqual(snap["latency_samples"], 100)
        self.assertEqual(snap["p50_latency_ms"], 5000.0)
        self.assertEqual(snap["p95_latency_ms"], 9500.0)
        self.assertEqual(snap["p95_ingest_latency_ms"], 20.0)
        self.assertEqual((snap["total_ingested"], snap["total_valid"], snap["total_invalid"]), (111, 102, 9))
        self.assertIsNone(snap["ingest_rate_1m"])  # không có Q5 thì không có tốc độ vào

    def test_hash_matches_contract_and_publish_swallows_errors(self):
        snap = self.metrics.snapshot({"q5_serving": [progress(self.clock.t - 5, 1, 84)]})
        fields = self.metrics.to_hash(snap)
        contract = next(k for k in REDIS_KEYS["keys"] if k["pattern"] == KEY)
        self.assertEqual(set(fields), set(contract["fields"]))
        self.assertTrue(all(isinstance(v, str) for v in fields.values()))
        self.assertEqual(fields["p95_latency_ms"], "")
        self.assertEqual(json.loads(fields["queries"])[0]["name"], "q5_serving")

        class Query:
            name = "q5_serving"
            recentProgress = [progress(self.clock.t - 5, 1, 84)]

        class Broken:
            def hset(self, *a, **kw):
                raise ConnectionError("redis down")

        class Store:
            def __init__(self):
                self.calls = []
                self.fields = {}

            def hget(self, key, field):
                return self.fields.get(field)

            def hset(self, key, field=None, value=None, mapping=None):
                values = mapping if mapping is not None else {field: value}
                self.fields.update(values)
                self.calls.append((key, values))

        with self.assertLogs("pipeline_metrics", "WARNING"):
            self.assertFalse(self.metrics.publish(Broken(), [Query()]))
        store = Store()
        self.assertTrue(self.metrics.publish(store, [Query()]))
        self.assertEqual(store.calls[0][0], KEY)

        class BronzeQuery:
            name = "q1_bronze"
            recentProgress = [progress(self.clock.t - 5, 2, 100)]

        self.assertTrue(self.metrics.publish(store, [BronzeQuery()], queries_only=True))
        merged = json.loads(store.calls[-1][1]["queries"])
        self.assertEqual({q["name"] for q in merged}, {"q1_bronze", "q5_serving"})
        self.assertTrue(self.metrics.publish(store, [Query()]))
        final = json.loads(store.calls[-1][1]["queries"])
        self.assertEqual({q["name"] for q in final}, {"q1_bronze", "q5_serving"})

    def test_percentile(self):
        self.assertIsNone(percentile([], 0.95))
        self.assertEqual(percentile([1, 2, 3, 4], 0.5), 2.0)
        self.assertEqual(percentile([7], 0.95), 7.0)


class DailyStatsPlanTest(unittest.TestCase):
    TZ = CATALOG["topology"]["timezone"]

    def test_local_day_maps_to_two_utc_buckets(self):
        start, end = day_window(date(2026, 12, 5), self.TZ)
        self.assertEqual((start.isoformat(), end.isoformat()), ("2026-12-04T17:00:00+00:00", "2026-12-05T17:00:00+00:00"))
        self.assertEqual(utc_days(start, end), [date(2026, 12, 4), date(2026, 12, 5)])
        utc_start, utc_end = datetime(2026, 12, 5, tzinfo=timezone.utc), datetime(2026, 12, 6, tzinfo=timezone.utc)
        self.assertEqual(utc_days(utc_start, utc_end), [date(2026, 12, 5)])

    def test_coverage(self):
        day = date(2026, 12, 5)
        self.assertEqual(coverage(day, self.TZ, datetime(2026, 12, 6, 1, tzinfo=timezone.utc)), (86400, False))
        self.assertEqual(coverage(day, self.TZ, datetime(2026, 12, 4, 18, 30, tzinfo=timezone.utc)), (5400, True))
        with self.assertRaises(ValueError):
            coverage(day, self.TZ, datetime(2026, 12, 4, 16, tzinfo=timezone.utc))

    def test_topology_keys_cover_every_stream(self):
        keys = topology_keys(CATALOG)
        self.assertEqual(len(keys), CATALOG["topology"]["streams"])
        self.assertIn(("gh03", "_greenhouse", "water_level", 10), keys)
        self.assertIn(("gh01", "z4", "water_flow", 2), keys)
        self.assertNotIn(("gh01", "z1", "water_level", 10), keys)

    def test_parse_day_and_columns_match_cql(self):
        import re
        today = date(2026, 12, 6)
        self.assertEqual([parse_day(v, today) for v in ("today", "yesterday", "2026-11-30")],
                         [today, date(2026, 12, 5), date(2026, 11, 30)])
        cql = (ROOT / "packages/contracts/cql/schema.cql").read_text(encoding="utf-8")
        body = re.search(r"CREATE TABLE IF NOT EXISTS iot\.sensor_daily_stats \((.*?)PRIMARY KEY", cql, re.S).group(1)
        columns = tuple(line.strip().split()[0] for line in body.splitlines()
                        if line.strip() and not line.strip().startswith("--"))
        self.assertEqual(DAILY_STATS_COLUMNS, columns)


class SchedulerPlanTest(unittest.TestCase):
    tz = ZoneInfo("Asia/Ho_Chi_Minh")

    def at(self, day, hh, mm):
        return datetime(2026, 12, day, hh, mm, tzinfo=self.tz)

    def test_today_every_interval_and_yesterday_once_after_grace(self):
        plan = Plan(900, dtime(0, 10))
        now = self.at(6, 0, 2)
        self.assertEqual(plan.due(now), [date(2026, 12, 6)])  # trước 00:10: chưa chốt hôm qua
        plan.record(date(2026, 12, 6), now, True)
        self.assertEqual(plan.due(self.at(6, 0, 10)), [date(2026, 12, 5)])
        plan.record(date(2026, 12, 5), self.at(6, 0, 10), True)
        self.assertEqual(plan.due(self.at(6, 0, 16)), [])
        self.assertEqual(plan.due(self.at(6, 0, 17)), [date(2026, 12, 6)])
        plan.record(date(2026, 12, 6), self.at(6, 0, 17), True)
        self.assertEqual(plan.due(self.at(6, 9, 0)), [date(2026, 12, 6)])  # hôm qua đã chốt, không chạy lại

    def test_failed_finalize_retries_after_interval(self):
        plan = Plan(900, dtime(0, 10))
        now = self.at(6, 8, 0)
        self.assertEqual(plan.due(now), [date(2026, 12, 5), date(2026, 12, 6)])
        plan.record(date(2026, 12, 5), now, False)
        plan.record(date(2026, 12, 6), now, True)
        self.assertEqual(plan.due(now + timedelta(minutes=5)), [])
        self.assertEqual(plan.due(now + timedelta(minutes=15)), [date(2026, 12, 5), date(2026, 12, 6)])


if __name__ == "__main__":
    unittest.main()
