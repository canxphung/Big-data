"""API đọc Big Data (A04-06): lịch sử từ Cassandra có phân trang, zone, giá trị mới nhất, catalog.

Không cần Cassandra/Redis: session Cassandra giả mô phỏng phân trang theo `fetch_size`/`paging_state`
như driver thật (mỗi partition một ngày, `event_time` giảm dần).
"""
import pathlib
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.cassandra_readings import CassandraReadingsRepository  # noqa: E402
from src.core.ports import DependencyUnavailable, SensorPoint  # noqa: E402

UTC = timezone.utc


class FakeBound:
    def __init__(self, params):
        self.params, self.fetch_size = params, None


class FakePrepared:
    def __init__(self, cql):
        self.cql = cql

    def bind(self, params):
        return FakeBound(params)


class FakeResult:
    def __init__(self, rows, paging_state):
        self.current_rows, self.paging_state = rows, paging_state


class FakeFuture:
    """ResponseFuture của driver: lỗi truy vấn chỉ ném ra ở `result()`."""

    def __init__(self, run):
        self.result = run


class FakeSession:
    """Dữ liệu theo partition (gh, zone, sensor, day) → dòng sắp event_time giảm dần."""

    def __init__(self, rows=(), fail=None):
        self.partitions, self.queries, self.fail = {}, [], fail
        for gh, zone, sensor, ts, message_id in rows:
            self.partitions.setdefault((gh, zone, sensor, ts.date()), []).append(
                {"event_time": ts.replace(tzinfo=None), "message_id": message_id, "value": float(ts.minute),
                 "unit": "°C", "status": "normal", "quality": "valid", "source": "simulator", "seq": 1})
        for part in self.partitions.values():
            part.sort(key=lambda r: (r["event_time"], r["message_id"]), reverse=True)

    def prepare(self, cql):
        assert "ALLOW FILTERING" not in cql
        return FakePrepared(cql)

    def execute_async(self, bound, paging_state=None):
        return FakeFuture(lambda: self._read(bound, paging_state))

    def _read(self, bound, paging_state):
        if self.fail:
            raise self.fail
        gh, zone, sensor, day, lower, upper = bound.params
        self.queries.append((zone, day))
        rows = [r for r in self.partitions.get((gh, zone, sensor, day), [])
                if lower.replace(tzinfo=None) <= r["event_time"] < upper.replace(tzinfo=None)]
        offset = int(paging_state or b"0")
        page = rows[offset:offset + bound.fetch_size]
        more = offset + bound.fetch_size < len(rows)
        return FakeResult(page, str(offset + bound.fetch_size).encode() if more else None)


def every(start, end, step_s, gh="gh01", zone="z1", sensor="temperature"):
    rows, t, i = [], start, 0
    while t < end:
        rows.append((gh, zone, sensor, t, f"m-{i:05d}"))
        t += timedelta(seconds=step_s)
        i += 1
    return rows


def repo(session):
    return CassandraReadingsRepository(lambda: session, greenhouse_scope_sensors=["water_level"])


class CassandraReadingsTest(unittest.TestCase):
    def setUp(self):
        # 3 ngày dữ liệu, mỗi 20 phút một điểm → 216 điểm, vắt qua 2 lần đổi ngày UTC.
        self.start = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
        self.end = datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
        self.session = FakeSession(every(self.start, self.end, 1200))

    def test_paging_across_days_returns_every_point_once_newest_first(self):
        r, cursor, seen = repo(self.session), None, []
        while True:
            page = r.query_readings("gh01", "z1", "temperature", self.start, self.end, limit=50, cursor=cursor)
            self.assertLessEqual(len(page.points), 50)
            seen.extend(page.points)
            cursor = page.next_cursor
            if cursor is None:
                break
        stamps = [p.event_time for p in seen]
        self.assertEqual(len(stamps), 216)
        self.assertEqual(len({p.message_id for p in seen}), 216)  # không trùng, không sót giữa các trang
        self.assertEqual(stamps, sorted(stamps, reverse=True))
        self.assertEqual(stamps[0].tzinfo, UTC)
        self.assertTrue(all(isinstance(p, SensorPoint) for p in seen))

    def test_range_is_half_open_and_clipped_per_day(self):
        start, end = datetime(2026, 12, 4, 23, 0, tzinfo=UTC), datetime(2026, 12, 5, 1, 0, tzinfo=UTC)
        page = repo(self.session).query_readings("gh01", "z1", "temperature", start, end, limit=100)
        self.assertEqual(len(page.points), 6)  # 23:00, 23:20, 23:40, 00:00, 00:20, 00:40
        self.assertEqual(page.points[-1].event_time, start)
        self.assertNotIn(end, [p.event_time for p in page.points])
        self.assertIsNone(page.next_cursor)
        self.assertEqual([q[1] for q in self.session.queries], [date(2026, 12, 5), date(2026, 12, 4)])

    def test_water_level_reads_greenhouse_partition_and_returns_null_zone(self):
        session = FakeSession(every(self.start, self.start + timedelta(hours=1), 600, zone="_greenhouse",
                                    sensor="water_level"))
        page = repo(session).query_readings("gh01", "z3", "water_level", self.start, self.start + timedelta(hours=1))
        self.assertEqual(len(page.points), 6)
        self.assertEqual({p.zone_id for p in page.points}, {None})
        self.assertEqual({q[0] for q in session.queries}, {"_greenhouse"})

    def test_cursor_is_bound_to_its_query(self):
        r = repo(self.session)
        page = r.query_readings("gh01", "z1", "temperature", self.start, self.end, limit=10)
        with self.assertRaises(ValueError):
            r.query_readings("gh01", "z2", "temperature", self.start, self.end, limit=10, cursor=page.next_cursor)
        with self.assertRaises(ValueError):
            r.query_readings("gh01", "z1", "temperature", self.start, self.end, cursor="not-a-cursor")

    def test_validation(self):
        r = repo(self.session)
        naive = datetime(2026, 12, 4)
        for args in (("gh01", "z1", "temperature", naive, self.end),
                     ("gh01", "z1", "temperature", self.end, self.start),
                     ("gh01", "z1", "temperature", self.start, self.start + timedelta(days=8)),
                     ("gh01", None, "temperature", self.start, self.end)):
            with self.assertRaises(ValueError, msg=args):
                r.query_readings(*args)
        for limit in (0, 2001):
            with self.assertRaises(ValueError):
                r.query_readings("gh01", "z1", "temperature", self.start, self.end, limit=limit)

    def test_cassandra_failure_is_dependency_error_not_empty_result(self):
        with self.assertRaises(DependencyUnavailable):
            repo(FakeSession(fail=RuntimeError("NoHostAvailable"))).query_readings(
                "gh01", "z1", "temperature", self.start, self.end)


class FakeRedis:
    def __init__(self, hashes, sets):
        self.hashes, self.sets = hashes, sets

    def get(self, key):
        return None

    def smembers(self, key):
        return set(self.sets.get(key, ()))

    def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    def pipeline(self, transaction=True):
        redis, calls = self, []

        class Pipe:
            def hget(self, key, field):
                calls.append((redis.hget, key, field))

            def smembers(self, key):
                calls.append((redis.smembers, key))

            def execute(self):
                return [read(*args) for read, *args in calls]
        return Pipe()


class ReadApiTest(unittest.TestCase):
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
        self.factory.override('time_series_repository', self.repo)
        app = FastAPI()
        app.include_router(bigdata_routes.router, prefix="/api/bigdata")
        self.client = TestClient(app)

    def tearDown(self):
        self.factory.services.clear()
        self.factory.services.update(self.saved)

    def test_readings_maps_points_and_passes_cursor(self):
        from src.core.ports import ReadingsPage
        point = SensorPoint("gh01", "z1", "temperature", 25.5, "°C", datetime(2026, 12, 5, 8, 0, 1, 500000, tzinfo=UTC),
                            status="normal", quality="valid", source="simulator", message_id="m-1")
        self.repo.query_readings.return_value = ReadingsPage([point], next_cursor="c2")
        body = self.client.get("/api/bigdata/readings", params={
            "gh": "gh01", "zone": "z1", "sensor_type": "temperature", "from": "2026-12-05T00:00:00Z",
            "to": "2026-12-05T09:00:00+07:00", "limit": 10, "cursor": "c1"}).json()
        self.assertEqual(body["items"], [{"event_time": "2026-12-05T08:00:01.500Z", "value": 25.5, "status": "normal",
                                          "quality": "valid", "source": "simulator", "message_id": "m-1"}])
        self.assertEqual((body["unit"], body["zone_id"], body["next_cursor"]), ("°C", "z1", "c2"))
        args = self.repo.query_readings.call_args.args
        self.assertEqual(args[4], datetime(2026, 12, 5, 2, 0, tzinfo=UTC))  # +07:00 được đổi đúng
        self.assertEqual((args[5], args[6]), (10, "c1"))

    def test_readings_errors(self):
        base = {"gh": "gh01", "zone": "z1", "sensor_type": "temperature", "from": "2026-12-05T00:00:00Z",
                "to": "2026-12-05T01:00:00Z"}
        self.assertEqual(self.client.get("/api/bigdata/readings", params={**base, "sensor_type": "rain"}).status_code, 400)
        self.assertEqual(self.client.get("/api/bigdata/readings", params={**base, "zone": "z1/x"}).status_code, 400)
        self.assertEqual(self.client.get("/api/bigdata/readings", params={**base, "limit": 5000}).status_code, 422)
        self.repo.query_readings.side_effect = ValueError("khoảng from–to tối đa 7 ngày")
        self.assertEqual(self.client.get("/api/bigdata/readings", params=base).status_code, 400)
        self.repo.query_readings.side_effect = DependencyUnavailable("cassandra down")
        self.assertEqual(self.client.get("/api/bigdata/readings", params=base).status_code, 503)

    def test_water_level_readings_ignore_zone(self):
        from src.core.ports import ReadingsPage
        self.repo.query_readings.return_value = ReadingsPage([], None)
        body = self.client.get("/api/bigdata/readings", params={"gh": "gh01", "sensor_type": "water_level",
                                                                "from": "2026-12-05T00:00:00Z",
                                                                "to": "2026-12-05T01:00:00Z"}).json()
        self.assertEqual((body["zone_id"], body["unit"]), (None, "%"))
        self.assertIsNone(self.repo.query_readings.call_args.args[1])

    def test_zone_latest_keeps_scope_and_staleness(self):
        now = datetime.now(UTC)

        def latest(gh, zone, sensor):
            if sensor == "co2":
                return None
            age = 100 if sensor == "soil_ph" else 1  # soil_ph: stale_after 180 s → chưa stale; temperature 15 s
            return SensorPoint(gh, None if sensor == "water_level" else zone, sensor, 1.0, "u",
                               now - timedelta(seconds=age if sensor != "temperature" else 30), status="normal")
        self.repo.get_latest_many.side_effect = lambda gh, zone, sensors: {s: latest(gh, zone, s) for s in sensors}
        body = self.client.get("/api/bigdata/zones/gh01/z2/latest").json()
        self.assertEqual(len(body["readings"]), 10)
        self.assertIsNone(body["readings"]["co2"])
        self.assertEqual(body["readings"]["water_level"]["scope"], "greenhouse")
        self.assertTrue(body["readings"]["temperature"]["is_stale"])
        self.assertFalse(body["readings"]["soil_ph"]["is_stale"])
        self.assertEqual(self.client.get("/api/bigdata/zones/gh1/z2/latest").status_code, 400)

    def test_zones_lists_active_zones_with_last_seen(self):
        fresh = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        redis = FakeRedis(
            hashes={"gh:gh01:z:z1:latest:temperature": {"event_time": fresh},
                    "gh:gh01:z:z10:latest:co2": {"event_time": "2026-01-01T00:00:00.000Z"}},
            sets={"gh:gh01:active_zones": ["z10", "z1", "z2"]})
        self.factory.override('redis_client', MagicMock(redis=redis))
        body = self.client.get("/api/bigdata/zones").json()
        zones = body["greenhouses"][0]["zones"]
        self.assertEqual([z["zone_id"] for z in zones], ["z1", "z2", "z10"])  # sắp theo số, không theo chữ
        self.assertEqual([z["is_stale"] for z in zones], [False, True, True])
        self.assertEqual((zones[0]["last_seen"], zones[1]["last_seen"]), (fresh, None))

    def test_catalog(self):
        body = self.client.get("/api/bigdata/catalog").json()
        self.assertEqual((body["catalog_version"], len(body["sensors"])), ("1.1.0", 10))


if __name__ == '__main__':
    unittest.main()
