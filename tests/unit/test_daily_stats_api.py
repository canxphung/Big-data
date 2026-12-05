"""API thống kê ngày (batch B1, ADR-0005) và metrics pipeline (Redis pipeline:metrics:latest)."""
import json
import pathlib
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.cassandra_daily_stats import CassandraDailyStatsRepository  # noqa: E402
from src.adapters.bigdata.pipeline_metrics_reader import parse_metrics  # noqa: E402
from src.core.ports import DependencyUnavailable  # noqa: E402

NOW = datetime(2026, 12, 6, 3, 0, tzinfo=timezone.utc)


class DriverDate:
    """Giống cassandra.util.Date: không phải datetime.date, có .date()."""

    def __init__(self, d):
        self._d = d

    def date(self):
        return self._d


class StatsSession:
    def __init__(self, rows):
        self.rows, self.bound = rows, None

    def prepare(self, cql):
        assert "ALLOW FILTERING" not in cql
        prepared = MagicMock()
        prepared.bind.side_effect = lambda params: params
        return prepared

    def execute(self, bound):
        self.bound = bound
        gh, sensor, lo, hi = bound
        return [r for r in self.rows if lo <= r["day"].date() <= hi]


def stat_row(day, zone, count, **extra):
    row = {"day": DriverDate(day), "zone_id": zone, "avg_value": 25.0, "min_value": 20.0, "max_value": 30.0,
           "p95_value": 29.0, "stddev_value": 2.0, "count": count, "expected_count": 17280, "pct_in_range": 0.9,
           "completeness": count / 17280, "first_event": datetime(2026, 12, 4, 17, 0, 3), "last_event": None,
           "is_partial": False, "computed_at": datetime(2026, 12, 5, 17, 10)}
    row.update(extra)
    return row


class DailyStatsRepositoryTest(unittest.TestCase):
    def setUp(self):
        rows = [stat_row(date(2026, 12, d), z, 1000 * d) for d in (6, 5, 4) for z in ("z1", "z2")]
        rows.append(stat_row(date(2026, 12, 5), "_greenhouse", 8000))
        self.session = StatsSession(rows)
        self.repo = CassandraDailyStatsRepository(lambda: self.session, ["water_level"])

    def test_range_zone_filter_and_mapping(self):
        stats = self.repo.query("gh01", "temperature", date(2026, 12, 5), date(2026, 12, 6), "z2")
        self.assertEqual([(s["day"], s["zone_id"]) for s in stats], [("2026-12-06", "z2"), ("2026-12-05", "z2")])
        self.assertEqual(self.session.bound, ("gh01", "temperature", date(2026, 12, 5), date(2026, 12, 6)))
        first = stats[0]
        self.assertEqual((first["count"], first["expected_count"], first["p95"], first["is_partial"]), (6000, 17280, 29.0, False))
        self.assertEqual((first["first_event"], first["last_event"], first["computed_at"]),
                         ("2026-12-04T17:00:03.000Z", None, "2026-12-05T17:10:00.000Z"))

    def test_greenhouse_scope_ignores_zone(self):
        stats = self.repo.query("gh01", "water_level", date(2026, 12, 5), date(2026, 12, 5), "z1")
        self.assertEqual({s["zone_id"] for s in stats}, {None, "z1", "z2"})  # zone bị bỏ qua; _greenhouse → None
        self.assertIn(None, [s["zone_id"] for s in stats])

    def test_validation_and_dependency_errors(self):
        with self.assertRaises(ValueError):
            self.repo.query("gh01", "temperature", date(2026, 12, 6), date(2026, 12, 5))
        with self.assertRaises(ValueError):
            self.repo.query("gh01", "temperature", date(2026, 9, 1), date(2026, 12, 5))
        failing = CassandraDailyStatsRepository(MagicMock(side_effect=RuntimeError("NoHostAvailable")), [])
        with self.assertRaises(DependencyUnavailable):
            failing.query("gh01", "temperature", date(2026, 12, 5), date(2026, 12, 6))


class PipelineMetricsParseTest(unittest.TestCase):
    def raw(self, updated_at, **over):
        h = {"updated_at": updated_at, "started_at": "2026-12-06T02:00:00.000Z", "window_s": "60",
             "ingest_rate_1m": "16.7", "processing_rate_1m": "410.2", "p50_latency_ms": "2810.0",
             "p95_latency_ms": "5120.5", "p95_ingest_latency_ms": "", "latency_samples": "1002",
             "spark_lag_events": "0", "total_ingested": "60120", "total_valid": "60100", "total_invalid": "20",
             "queries": json.dumps([{"name": "q5_serving", "batch_id": 7}])}
        h.update(over)
        return h

    def test_ok_stale_and_unavailable(self):
        ok = parse_metrics(self.raw("2026-12-06T02:59:50.000Z"), NOW)
        self.assertEqual((ok["status"], ok["age_s"], ok["ingest_rate_1m"], ok["total_ingested"]), ("ok", 10.0, 16.7, 60120))
        self.assertIsNone(ok["p95_ingest_latency_ms"])
        self.assertEqual(ok["queries"][0]["name"], "q5_serving")
        stale = parse_metrics({k.encode(): v.encode() for k, v in self.raw("2026-12-06T02:58:00.000Z").items()}, NOW)
        self.assertEqual((stale["status"], stale["age_s"], stale["p95_latency_ms"]), ("stale", 120.0, 5120.5))
        empty = parse_metrics({}, NOW)
        self.assertEqual((empty["status"], empty["updated_at"], empty["queries"], empty["stale_after_s"]),
                         ("unavailable", None, [], 30))
        broken = parse_metrics(self.raw("not-a-time", queries="{", window_s="x"), NOW)
        self.assertEqual((broken["status"], broken["queries"], broken["window_s"]), ("stale", [], None))


class DailyStatsRoutesTest(unittest.TestCase):
    def setUp(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi chưa cài")
        from src.api.routes import bigdata_routes
        from src.infrastructure import get_service_factory

        self.factory = get_service_factory()
        self.saved = dict(self.factory.services)
        self.repo = MagicMock()
        self.redis = MagicMock()
        self.factory.override('daily_stats_repository', self.repo)
        self.factory.override('redis_client', MagicMock(redis=self.redis))
        app = FastAPI()
        app.include_router(bigdata_routes.router, prefix="/api/bigdata")
        self.client = TestClient(app)

    def tearDown(self):
        self.factory.services.clear()
        self.factory.services.update(self.saved)

    def test_daily_stats_defaults_to_last_days_in_local_time(self):
        self.repo.query.return_value = [{"day": "2026-12-06", "zone_id": "z1"}]
        body = self.client.get("/api/bigdata/daily-stats", params={"gh": "gh01", "sensor_type": "humidity", "zone": "z1",
                                                                   "days": 3}).json()
        today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
        gh, sensor, lo, hi, zone = self.repo.query.call_args.args
        self.assertEqual((gh, sensor, zone, hi - lo, hi), ("gh01", "humidity", "z1", timedelta(days=2), today))
        self.assertEqual((body["timezone"], body["dataset"], body["unit"], body["period_s"], body["to_day"]),
                         ("Asia/Ho_Chi_Minh", "live", "%", 5, today.isoformat()))

    def test_daily_stats_explicit_range_and_errors(self):
        self.repo.query.return_value = []
        body = self.client.get("/api/bigdata/daily-stats", params={"gh": "gh02", "sensor_type": "water_level", "zone": "z3",
                                                                   "from": "2026-12-01", "to": "2026-12-05"}).json()
        self.assertEqual(self.repo.query.call_args.args, ("gh02", "water_level", date(2026, 12, 1), date(2026, 12, 5), None))
        self.assertIsNone(body["zone_id"])
        get = lambda **p: self.client.get("/api/bigdata/daily-stats", params={"gh": "gh01", "sensor_type": "humidity", **p})
        self.assertEqual(get(**{"from": "2026-12-01"}).status_code, 400)
        self.assertEqual(get(days=0).status_code, 422)
        self.assertEqual(get(days=91).status_code, 422)
        self.assertEqual(self.client.get("/api/bigdata/daily-stats", params={"gh": "gh01", "sensor_type": "rain"}).status_code, 400)
        self.repo.query.side_effect = ValueError("from–to tối đa 90 ngày")
        self.assertEqual(get(**{"from": "2026-01-01", "to": "2026-12-01"}).status_code, 400)
        self.repo.query.side_effect = DependencyUnavailable("cassandra down")
        self.assertEqual(get().status_code, 503)

    def test_pipeline_metrics_route(self):
        from redis import ConnectionError as RedisConnectionError

        self.redis.hgetall.return_value = {}
        body = self.client.get("/api/bigdata/pipeline/metrics").json()
        self.assertEqual((body["status"], body["ingest_rate_1m"]), ("unavailable", None))
        self.assertIn("server_time", body)
        self.redis.hgetall.side_effect = RedisConnectionError("refused")
        self.assertEqual(self.client.get("/api/bigdata/pipeline/metrics").status_code, 503)


if __name__ == '__main__':
    unittest.main()
