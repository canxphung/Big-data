"""Core phục hồi khi Redis/Cassandra tắt rồi chạy lại (fault matrix F5, F6 trong docs/reports/fault-matrix.md).

F5: sau khi Cassandra restart, /readings phải hết 503 mà không cần restart core.
F6: lúc Redis tắt, các route Big Data phải trả 503 nhanh, không treo hay trả 500.
Không cần Redis/Cassandra/driver Cassandra: client và module driver đều là bản giả.
"""
import os
import pathlib
import sys
import types
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.cassandra_paging import DayPager  # noqa: E402
from src.core.ports import DependencyUnavailable  # noqa: E402


class FakeHost:
    def __init__(self):
        self.is_up = True


class FakeCluster:
    instances = []
    fail = False

    def __init__(self, contact_points, **kwargs):
        self.contact_points, self.kwargs, self.shut = contact_points, kwargs, False
        self.host = FakeHost()
        self.metadata = SimpleNamespace(all_hosts=lambda: [self.host])
        FakeCluster.instances.append(self)

    def connect(self):
        if FakeCluster.fail:
            raise RuntimeError("NoHostAvailable")
        return SimpleNamespace(cluster=self, row_factory=None, default_timeout=None)

    def shutdown(self):
        self.shut = True


def fake_driver_modules():
    cluster = types.ModuleType("cassandra.cluster")
    cluster.Cluster = FakeCluster
    policies = types.ModuleType("cassandra.policies")
    policies.ConstantReconnectionPolicy = lambda delay, max_attempts: ("constant", delay, max_attempts)
    policies.RoundRobinPolicy = lambda: "round_robin"
    query = types.ModuleType("cassandra.query")
    query.dict_factory = "dict_factory"
    return {"cassandra": types.ModuleType("cassandra"), "cassandra.cluster": cluster,
            "cassandra.policies": policies, "cassandra.query": query}


class CassandraSessionRecoveryTest(unittest.TestCase):
    def setUp(self):
        from src.infrastructure import get_service_factory

        self.factory = get_service_factory()
        self.saved = dict(self.factory.services)
        self.saved_retry_at = self.factory._cassandra_retry_at
        self.factory.services.pop('cassandra_session', None)
        self.factory._cassandra_retry_at = 0.0
        FakeCluster.instances, FakeCluster.fail = [], False
        patches = [patch.dict(sys.modules, fake_driver_modules()),
                   patch.dict(os.environ, {"CASSANDRA_HOST": "cassandra",
                                           "CASSANDRA_RETRY_COOLDOWN_S": "60"})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.factory.services.clear()
        self.factory.services.update(self.saved)
        self.factory._cassandra_retry_at = self.saved_retry_at

    def test_reuses_session_while_a_host_is_up(self):
        first = self.factory.create_cassandra_session()
        self.assertIs(self.factory.create_cassandra_session(), first)
        self.assertEqual(len(FakeCluster.instances), 1)
        self.assertEqual(FakeCluster.instances[0].contact_points, ["cassandra"])
        self.assertEqual(FakeCluster.instances[0].kwargs["reconnection_policy"], ("constant", 2.0, None))
        self.assertEqual((first.row_factory, first.default_timeout), ("dict_factory", 10))

    def test_recreates_session_when_every_host_is_down(self):
        first = self.factory.create_cassandra_session()
        FakeCluster.instances[0].host.is_up = False  # Cassandra đã restart, driver chưa thấy host lên lại
        second = self.factory.create_cassandra_session()
        self.assertIsNot(second, first)
        self.assertTrue(FakeCluster.instances[0].shut)
        self.assertEqual(len(FakeCluster.instances), 2)

    def test_unknown_host_state_keeps_session(self):
        first = self.factory.create_cassandra_session()
        FakeCluster.instances[0].host.is_up = None  # driver chưa xác định: không phải down
        self.assertIs(self.factory.create_cassandra_session(), first)

    def test_failed_connect_is_not_cached_and_backs_off(self):
        FakeCluster.fail = True
        with self.assertRaises(DependencyUnavailable):
            self.factory.create_cassandra_session()
        self.assertTrue(FakeCluster.instances[0].shut)
        with self.assertRaises(DependencyUnavailable):  # trong cooldown: không thử kết nối lần nữa
            self.factory.create_cassandra_session()
        self.assertEqual(len(FakeCluster.instances), 1)
        FakeCluster.fail = False
        self.factory._cassandra_retry_at = 0.0  # hết cooldown
        session = self.factory.create_cassandra_session()
        self.assertIs(self.factory.services['cassandra_session'], session)
        self.assertEqual(self.factory._cassandra_retry_at, 0.0)


class DayPagerReprepareTest(unittest.TestCase):
    def test_prepares_again_for_a_new_session(self):
        class Session:
            def __init__(self):
                self.prepared = 0

            def prepare(self, cql):
                self.prepared += 1
                return MagicMock()

            def execute_async(self, bound, paging_state=None):
                return SimpleNamespace(result=lambda: SimpleNamespace(current_rows=[], paging_state=None))

        sessions = [Session(), Session()]
        current = {"session": sessions[0]}
        pager = DayPager(lambda: current["session"], "SELECT ...")
        start, end = datetime(2026, 12, 5, tzinfo=timezone.utc), datetime(2026, 12, 6, tzinfo=timezone.utc)
        pager.page(("gh01",), start, end, 10, None, "p")
        pager.page(("gh01",), start, end, 10, None, "p")
        self.assertEqual(sessions[0].prepared, 1)
        current["session"] = sessions[1]
        pager.page(("gh01",), start, end, 10, None, "p")
        self.assertEqual(sessions[1].prepared, 1)


class RedisClientTimeoutTest(unittest.TestCase):
    def test_connect_and_socket_timeouts_are_set(self):
        from src.infrastructure.database import redis_client

        with patch.object(redis_client.redis, "Redis") as redis_cls, \
                patch.dict(os.environ, {"REDIS_SOCKET_TIMEOUT_S": "2.5"}):
            redis_client.RedisClient("redis", 6379)
        kwargs = redis_cls.call_args.kwargs
        self.assertEqual((kwargs["socket_connect_timeout"], kwargs["socket_timeout"]), (3.0, 2.5))


class HealthDoesNotBlockEventLoopTest(unittest.TestCase):
    def test_health_check_is_a_sync_handler(self):
        """`/health` gọi Redis đồng bộ và bị Docker gọi mỗi 10 s: nếu là `async def` thì khóa event loop khi Redis tắt."""
        import ast

        tree = ast.parse((CORE_PATH / "main.py").read_text(encoding="utf-8"))
        handler = next(n for n in tree.body if getattr(n, "name", None) == "health_check")
        self.assertIsInstance(handler, ast.FunctionDef)


class RedisDownRoutesTest(unittest.TestCase):
    def setUp(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi chưa cài")
        from redis import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError

        from src.api.routes import bigdata_routes
        from src.infrastructure import get_service_factory

        self.factory = get_service_factory()
        self.saved = dict(self.factory.services)
        redis = MagicMock()
        redis.pipeline.return_value.execute.side_effect = RedisTimeoutError("Timeout reading from socket")
        redis.hgetall.side_effect = RedisConnectionError("Error connecting to redis:6379")
        latest = MagicMock()
        latest.get_latest_many.side_effect = RedisConnectionError("Error connecting to redis:6379")
        status_reader = MagicMock(redis=redis)
        pump = MagicMock()
        pump.send.side_effect = RedisConnectionError("Error connecting to redis:6379")
        self.factory.override('redis_client', MagicMock(redis=redis))
        self.factory.override('time_series_repository', latest)
        self.patches = [patch.object(type(self.factory), "command_status_reader", lambda _self: status_reader),
                        patch.object(type(self.factory), "create_pump_command_service", lambda _self: pump)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        app = FastAPI()
        app.include_router(bigdata_routes.router, prefix="/api/bigdata")
        self.client = TestClient(app, raise_server_exceptions=False)

    def tearDown(self):
        self.factory.services.clear()
        self.factory.services.update(self.saved)

    def test_redis_errors_become_503(self):
        for method, path in (("get", "/api/bigdata/zones"),
                             ("get", "/api/bigdata/zones/gh01/z1/latest"),
                             ("get", "/api/bigdata/zones/gh01/z1/pump"),
                             ("post", "/api/bigdata/zones/gh01/z1/pump/on")):
            with self.subTest(path=path):
                self.assertEqual(getattr(self.client, method)(path).status_code, 503)


if __name__ == '__main__':
    unittest.main()
