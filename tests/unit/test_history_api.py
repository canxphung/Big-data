"""API aggregates (Spark Q3) và alerts (Spark Q4): repository Cassandra có phân trang/lọc, và route.

Session Cassandra giả mô phỏng phân trang của driver (`fetch_size`/`paging_state`) trên các partition theo ngày.
"""
import pathlib
import random
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.cassandra_history import CassandraAggregatesRepository, CassandraAlertsRepository  # noqa: E402
from src.core.ports import DependencyUnavailable  # noqa: E402

UTC = timezone.utc
START = datetime(2026, 12, 3, 22, 0, tzinfo=UTC)


class Bound:
    def __init__(self, params):
        self.params, self.fetch_size = params, None


class Prepared:
    def bind(self, params):
        return Bound(params)


class Result:
    def __init__(self, rows, paging_state):
        self.current_rows, self.paging_state = rows, paging_state


class Future:
    """ResponseFuture của driver."""

    def __init__(self, session, run):
        self.session, self.run = session, run

    def result(self):
        if self.session.waiting:
            self.session.round_trips, self.session.waiting = self.session.round_trips + 1, 0
        return self.run()


class DaySession:
    """`rows`: (partition key không gồm day, dict dòng); dòng có cột thời gian `time_col` (aware, UTC)."""

    def __init__(self, rows, time_col):
        self.time_col, self.partitions, self.queries = time_col, {}, 0
        self.waiting, self.round_trips, self.read_rows = 0, 0, 0
        for key, row in rows:
            stored = dict(row, **{time_col: row[time_col].replace(tzinfo=None)})
            self.partitions.setdefault(tuple(key) + (row[time_col].date(),), []).append(stored)
        for part in self.partitions.values():
            part.sort(key=lambda r: r[time_col], reverse=True)

    def prepare(self, cql):
        assert "ALLOW FILTERING" not in cql
        return Prepared()

    def execute_async(self, bound, paging_state=None):
        """Các truy vấn gửi đi trước lần chờ kết quả kế tiếp tính chung một lượt đi về."""
        self.queries += 1
        self.waiting += 1
        return Future(self, lambda: self._read(bound, paging_state))

    def _read(self, bound, paging_state):
        *key, day, lower, upper = bound.params
        rows = [r for r in self.partitions.get(tuple(key) + (day,), [])
                if lower.replace(tzinfo=None) <= r[self.time_col] < upper.replace(tzinfo=None)]
        offset = int(paging_state or b"0")
        more = offset + bound.fetch_size < len(rows)
        self.read_rows += len(rows[offset:offset + bound.fetch_size])
        return Result(rows[offset:offset + bound.fetch_size], str(offset + bound.fetch_size).encode() if more else None)


def all_pages(fetch, limit):
    items, cursor, pages = [], None, 0
    while True:
        page, cursor = fetch(limit, cursor)
        assert len(page) <= limit
        items += page
        pages += 1
        if cursor is None:
            return items, pages


class AggregatesRepositoryTest(unittest.TestCase):
    def setUp(self):
        rows = []
        for minute in range(240):  # 4 giờ vắt qua nửa đêm UTC, 4 zone mỗi phút
            ws = START + timedelta(minutes=minute)
            for zone in ("z1", "z2", "z3", "z4"):
                rows.append((("gh01", "temperature"), {"window_start": ws, "zone_id": zone, "window_end": ws + timedelta(minutes=1),
                                                        "avg_value": 20.0 + minute / 100, "min_value": 19.0, "max_value": 21.0,
                                                        "stddev_value": 0.5, "count": 12, "is_final": True}))
            rows.append((("gh01", "water_level"), {"window_start": ws, "zone_id": "_greenhouse", "window_end": ws + timedelta(minutes=1),
                                                    "avg_value": 80.0, "min_value": 79.0, "max_value": 81.0, "stddev_value": None,
                                                    "count": 6, "is_final": True}))
        self.session = DaySession(rows, "window_start")
        self.repo = CassandraAggregatesRepository(lambda: self.session, ["water_level"])

    def test_zone_filter_does_not_break_paging(self):
        end = START + timedelta(hours=4)
        items, pages = all_pages(lambda limit, cursor: self.repo.query("gh01", "temperature", START, end, "z3", limit, cursor), 50)
        starts = [i["window_start"] for i in items]
        self.assertEqual(len(items), 240)
        self.assertEqual({i["zone_id"] for i in items}, {"z3"})
        self.assertEqual(len(set(starts)), 240)  # không trùng, không sót qua nửa đêm và các trang
        self.assertEqual(starts, sorted(starts, reverse=True))
        self.assertGreater(pages, 4)
        self.assertEqual(items[0]["window_start"], "2026-12-04T01:59:00.000Z")
        self.assertEqual((items[0]["count"], items[0]["is_final"], items[0]["window_end"]), (12, True, "2026-12-04T02:00:00.000Z"))

    def test_one_zone_over_a_day_boundary_is_one_round_trip(self):
        end = START + timedelta(hours=4)
        items, cursor = self.repo.query("gh01", "temperature", START, end, "z3", limit=2000)
        self.assertEqual((len(items), cursor), (240, None))
        # Hai ngày UTC hỏi cùng lúc, mỗi dòng đọc đúng một lần. Trước đây trang teo dần còn 3/4 sau mỗi lượt.
        self.assertEqual((self.session.queries, self.session.round_trips, self.session.read_rows), (2, 1, 960))

    def test_limit_smaller_than_a_day_still_pages_exactly(self):
        end = START + timedelta(hours=4)
        for limit in (119, 120, 121, 200, 239, 240, 241):  # 120 dòng mỗi ngày của zone
            items, _ = all_pages(lambda n, cursor: self.repo.query("gh01", "temperature", START, end, "z3", n, cursor), limit)
            self.assertEqual([i["window_start"] for i in items], sorted({i["window_start"] for i in items}, reverse=True), limit)
            self.assertEqual(len(items), 240, limit)

    def test_all_zones_and_greenhouse_scope(self):
        end = START + timedelta(minutes=10)
        items, _ = self.repo.query("gh01", "temperature", START, end, limit=2000)
        self.assertEqual(len(items), 40)
        tank, _ = self.repo.query("gh01", "water_level", START, end, zone_id="z2", limit=2000)  # zone bị bỏ qua
        self.assertEqual((len(tank), {i["zone_id"] for i in tank}), (10, {None}))

    def test_validation_and_dependency_errors(self):
        with self.assertRaises(ValueError):
            self.repo.query("gh01", "temperature", START, START + timedelta(days=32))
        with self.assertRaises(ValueError):
            self.repo.query("gh01", "temperature", START.replace(tzinfo=None), START + timedelta(hours=1))
        failing = CassandraAggregatesRepository(MagicMock(side_effect=RuntimeError("NoHostAvailable")), [])
        with self.assertRaises(DependencyUnavailable):
            failing.query("gh01", "temperature", START, START + timedelta(hours=1))


class AlertsRepositoryTest(unittest.TestCase):
    def setUp(self):
        rows = []
        rules = ["threshold", "device_silent", "pump_no_flow", "out_of_range"]
        for i in range(120):
            started = START + timedelta(minutes=2 * i)
            rows.append((("gh01",), {
                "event_time": started, "alert_id": f"{i:024x}", "zone_id": "_greenhouse" if i % 10 == 0 else f"z{1 + i % 4}",
                "device_id": f"dev-{i}", "sensor_type": "humidity", "rule": rules[i % 4],
                "severity": "critical" if i % 3 == 0 else "warning", "value": 81.0, "threshold": 80.0, "message": "m",
                "resolved": i % 2 == 0, "resolved_at": started + timedelta(minutes=1) if i % 2 == 0 else None}))
        self.rows = [r for _, r in rows]
        self.repo = CassandraAlertsRepository(lambda: DaySession(rows, "event_time"))
        self.end = START + timedelta(hours=5)

    def test_filters_keep_paging_exact(self):
        for kwargs in ({"severity": "critical"}, {"status": "active"}, {"rule": "device_silent", "status": "resolved"}, {}):
            expected = [r for r in self.rows
                        if (not kwargs.get("severity") or r["severity"] == kwargs["severity"])
                        and (not kwargs.get("rule") or r["rule"] == kwargs["rule"])
                        and (kwargs.get("status", "all") == "all" or r["resolved"] == (kwargs["status"] == "resolved"))]
            items, _ = all_pages(lambda limit, cursor: self.repo.query("gh01", START, self.end, limit=limit, cursor=cursor,
                                                                       **kwargs), 7)
            self.assertEqual([i["alert_id"] for i in items], [r["alert_id"] for r in sorted(expected, key=lambda r: r["event_time"], reverse=True)],
                             kwargs)

    def _throttled(self, failures):
        """Phiên trả lỗi quá tải của Cosmos DB cho `failures` truy vấn đầu, như driver thật: bọc trong NoHostAvailable."""
        class OverloadedErrorMessage(Exception):
            pass

        class NoHostAvailable(Exception):
            errors = {"host": OverloadedErrorMessage("Request rate is large: ActivityID=x, RetryAfterMs=70, Additional")}

        rows = [(("gh01",), row) for row in self.rows]
        session, left = DaySession(rows, "event_time"), [failures]
        execute_async = session.execute_async

        def flaky(bound, paging_state=None):
            if left[0] > 0:
                left[0] -= 1
                return MagicMock(result=MagicMock(side_effect=NoHostAvailable()))
            return execute_async(bound, paging_state)
        session.execute_async = flaky
        return CassandraAlertsRepository(lambda: session)

    def test_overload_is_retried_after_a_wait_instead_of_failing(self):
        expected = self.repo.query("gh01", START, self.end, limit=500)
        with patch("src.adapters.bigdata.cassandra_paging.clock.sleep") as sleep:
            self.assertEqual(self._throttled(3).query("gh01", START, self.end, limit=500), expected)
        waits = [call.args[0] for call in sleep.call_args_list]
        self.assertEqual(len(waits), 3)
        self.assertTrue(all(0.07 <= wait <= 0.6 for wait in waits), waits)  # không sớm hơn RetryAfterMs

    def test_lasting_overload_and_other_errors_still_become_dependency_errors(self):
        with patch("src.adapters.bigdata.cassandra_paging.clock.sleep") as sleep:
            with self.assertRaises(DependencyUnavailable):
                self._throttled(1000).query("gh01", START, self.end)
            self.assertEqual(sleep.call_count, 4)
            broken = MagicMock()
            broken.execute_async.side_effect = RuntimeError("mất kết nối")
            with self.assertRaises(DependencyUnavailable):
                CassandraAlertsRepository(lambda: broken).query("gh01", START, self.end)
            self.assertEqual(sleep.call_count, 4)  # lỗi khác không chờ

    def test_paging_over_many_days_matches_plain_filter(self):
        rng = random.Random(7)
        for case in range(60):
            days, end = rng.randint(1, 12), START + timedelta(days=12)
            rows = []
            for day in range(days):
                for i in range(rng.choice([0, 0, 1, 3, 25])):
                    started = START + timedelta(days=day, seconds=rng.randrange(86400))
                    rows.append((("gh01",), {"event_time": started, "alert_id": f"{day}-{i}", "zone_id": "z1", "device_id": "d",
                                             "sensor_type": "humidity", "rule": "threshold", "severity": "warning", "value": 1.0,
                                             "threshold": 0.0, "message": "m", "resolved": rng.random() < 0.7, "resolved_at": None}))
            session, limit, status = DaySession(rows, "event_time"), rng.randint(1, 40), rng.choice(["all", "active"])
            repo = CassandraAlertsRepository(lambda: session)
            items, _ = all_pages(lambda n, cursor: repo.query("gh01", START, end, status=status, limit=n, cursor=cursor), limit)
            wanted = [r for _, r in rows if status == "all" or not r["resolved"]]
            self.assertCountEqual([i["alert_id"] for i in items], [r["alert_id"] for r in wanted], (case, limit, status))
            self.assertEqual([i["started_at"] for i in items], sorted((i["started_at"] for i in items), reverse=True))

    def test_a_week_of_alerts_is_one_round_trip(self):
        session = DaySession([(("gh01",), r) for r in self.rows], "event_time")
        repo = CassandraAlertsRepository(lambda: session)
        items, cursor = repo.query("gh01", self.end - timedelta(days=7), self.end, status="active", limit=500)
        self.assertEqual((len(items), cursor), (60, None))
        self.assertEqual((session.queries, session.round_trips), (8, 1))  # 7 ngày chạm 8 ngày UTC

    def test_maps_fields(self):
        items, _ = self.repo.query("gh01", START, START + timedelta(minutes=1), limit=10)
        self.assertEqual(items, [{"alert_id": "0" * 24, "started_at": "2026-12-03T22:00:00.000Z", "zone_id": None,
                                  "device_id": "dev-0", "sensor_type": "humidity", "rule": "threshold", "severity": "critical",
                                  "value": 81.0, "threshold": 80.0, "message": "m", "resolved": True,
                                  "resolved_at": "2026-12-03T22:01:00.000Z"}])

    def test_rejects_unknown_filters_and_foreign_cursor(self):
        for kwargs in ({"severity": "info"}, {"rule": "rain"}, {"status": "open"}):
            with self.assertRaises(ValueError):
                self.repo.query("gh01", START, self.end, **kwargs)
        _, cursor = self.repo.query("gh01", START, self.end, limit=3)
        with self.assertRaises(ValueError):
            self.repo.query("gh01", START, self.end, severity="critical", limit=3, cursor=cursor)


class HistoryRoutesTest(unittest.TestCase):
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
        self.aggs, self.alerts = MagicMock(), MagicMock()
        self.factory.override('aggregates_repository', self.aggs)
        self.factory.override('alerts_repository', self.alerts)
        app = FastAPI()
        app.include_router(bigdata_routes.router, prefix="/api/bigdata")
        self.client = TestClient(app)

    def tearDown(self):
        self.factory.services.clear()
        self.factory.services.update(self.saved)

    def test_aggregates_route(self):
        self.aggs.query.return_value = ([{"window_start": "2026-12-05T10:00:00.000Z", "count": 12}], "next")
        body = self.client.get("/api/bigdata/aggregates", params={"gh": "gh01", "sensor_type": "humidity", "zone": "z2",
                                                                  "from": "2026-12-05T09:00:00Z", "to": "2026-12-05T11:00:00Z"}).json()
        self.assertEqual((body["unit"], body["zone_id"], body["final_only"], body["next_cursor"]), ("%", "z2", True, "next"))
        self.assertEqual(self.aggs.query.call_args.args[4], "z2")
        tank = self.client.get("/api/bigdata/aggregates", params={"gh": "gh01", "sensor_type": "water_level", "zone": "z2",
                                                                  "from": "2026-12-05T09:00:00Z", "to": "2026-12-05T11:00:00Z"}).json()
        self.assertIsNone(tank["zone_id"])
        self.assertIsNone(self.aggs.query.call_args.args[4])
        self.assertEqual(self.client.get("/api/bigdata/aggregates", params={"gh": "gh01", "sensor_type": "rain",
                                                                            "from": "2026-12-05T09:00:00Z",
                                                                            "to": "2026-12-05T11:00:00Z"}).status_code, 400)
        self.aggs.query.side_effect = DependencyUnavailable("cassandra down")
        self.assertEqual(self.client.get("/api/bigdata/aggregates", params={"gh": "gh01", "sensor_type": "humidity",
                                                                            "from": "2026-12-05T09:00:00Z",
                                                                            "to": "2026-12-05T11:00:00Z"}).status_code, 503)

    def test_alerts_route_defaults_to_last_seven_days(self):
        self.alerts.query.return_value = ([{"alert_id": "a"}], None)
        body = self.client.get("/api/bigdata/alerts", params={"gh": "gh02", "status": "active", "severity": "critical"}).json()
        self.assertEqual((body["alerts"], body["next_cursor"]), ([{"alert_id": "a"}], None))
        gh, start, end, severity, rule, status, limit, cursor = self.alerts.query.call_args.args
        self.assertEqual((gh, severity, rule, status, limit), ("gh02", "critical", None, "active", 100))
        self.assertEqual(end - start, timedelta(days=7))
        self.alerts.query.side_effect = ValueError("status phải là một trong all, active, resolved")
        self.assertEqual(self.client.get("/api/bigdata/alerts", params={"gh": "gh02", "status": "open"}).status_code, 400)
        self.assertEqual(self.client.get("/api/bigdata/alerts", params={"gh": "x"}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
