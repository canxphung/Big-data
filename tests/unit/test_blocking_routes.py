"""Route của core-operations không được chặn event loop.

Service bên dưới gọi Redis/Kafka/Cassandra kiểu đồng bộ. Route khai báo `async def` mà không `await` chạy ngay trên event
loop: đo trên site, 8 request `/control/status` cùng lúc làm `/catalog` từ 0,2 s thành 5,2 s.
"""
import ast
import asyncio
import pathlib
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

try:
    import httpx
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except ImportError:
    FastAPI = None


def async_routes_without_await(source: str):
    """Tên các hàm `async def` gắn `@router...` mà thân không có await/async for/async with."""
    names = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.AsyncFunctionDef) and any("router." in ast.unparse(d) for d in node.decorator_list):
            if not any(isinstance(n, (ast.Await, ast.AsyncFor, ast.AsyncWith)) for n in ast.walk(node)):
                names.append(node.name)
    return names


class RouteSourceTest(unittest.TestCase):
    """Đọc mã nguồn, không import: sensor_routes mở kết nối Redis ngay lúc import."""

    def test_no_route_blocks_the_event_loop(self):
        files = sorted((CORE_PATH / "src/api/routes").glob("*_routes.py"))
        self.assertGreaterEqual(len(files), 8)
        self.assertEqual({f.name: names for f in files if (names := async_routes_without_await(f.read_text("utf-8")))}, {})

    def test_checker_finds_a_blocking_route(self):
        self.assertEqual(async_routes_without_await("@router.get('/x')\nasync def x():\n    return redis.get('k')\n"), ["x"])
        self.assertEqual(async_routes_without_await("@router.get('/x')\nasync def x():\n    return await y()\n"), [])


@unittest.skipIf(FastAPI is None, "fastapi chưa cài")
class BlockingRoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src.api.routes import bigdata_routes, control_routes
        cls.control = control_routes
        cls.app = FastAPI()
        cls.app.include_router(bigdata_routes.router, prefix="/api/bigdata")
        cls.app.include_router(control_routes.router, prefix="/api/control")

    def setUp(self):
        self.manager = MagicMock()
        self.app.dependency_overrides[self.control.get_irrigation_manager] = lambda: self.manager
        self.addCleanup(self.app.dependency_overrides.clear)

    def test_slow_status_does_not_delay_other_requests(self):
        def slow():
            time.sleep(0.3)
            return {"ok": True}
        self.manager.get_system_status.side_effect = slow

        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://core") as client:
                started = time.perf_counter()  # trước sleep: event loop bị chặn thì chính sleep cũng về trễ
                status = [asyncio.create_task(client.get("/api/control/status")) for _ in range(8)]
                await asyncio.sleep(0.05)
                catalog = await client.get("/api/bigdata/catalog")
                elapsed = time.perf_counter() - started
                return catalog, elapsed, await asyncio.gather(*status)

        catalog, elapsed, statuses = asyncio.run(run())
        self.assertEqual([r.status_code for r in (catalog, *statuses)], [200] * 9)
        self.assertLess(elapsed, 0.2)  # chạy lần lượt trên event loop thì chờ gần 8 x 0,3 s

    def test_writes_run_one_at_a_time(self):
        running, peak, guard = 0, 0, threading.Lock()

        def start():
            nonlocal running, peak
            with guard:
                running += 1
                peak = max(peak, running)
            time.sleep(0.02)
            with guard:
                running -= 1
            return {"success": True}
        self.manager.start_system.side_effect = start

        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://core") as client:
                return await asyncio.gather(*(client.post("/api/control/system/start") for _ in range(6)))

        self.assertEqual([r.status_code for r in asyncio.run(run())], [200] * 6)
        self.assertEqual((self.manager.start_system.call_count, peak), (6, 1))

    def test_every_control_write_is_serialized(self):
        from src.infrastructure import dependencies
        for route in self.control.router.routes:
            if route.methods & {"POST", "PUT", "PATCH", "DELETE"}:
                inner = route.endpoint.__wrapped__  # dưới handle_exceptions
                self.assertIs(inner.__code__, dependencies.serialized(lambda: None).__code__, route.path)

    def test_errors_keep_their_status(self):
        client = TestClient(self.app)
        self.assertEqual(client.post("/api/control/system/dance").status_code, 400)
        self.manager.get_system_status.side_effect = RuntimeError("boom")
        self.assertEqual(client.get("/api/control/status").status_code, 500)

    def test_decorator_rejects_async_handlers(self):
        from src.infrastructure.dependencies import handle_exceptions

        async def handler():
            return None
        with self.assertRaises(TypeError):
            handle_exceptions(handler)


class PumpStateConcurrencyTest(unittest.TestCase):
    def test_parallel_status_reads_count_runtime_once(self):
        """Thiết bị vừa tắt, nhiều request đọc trạng thái cùng lúc: thời gian chạy chỉ được cộng một lần."""
        from datetime import datetime, timedelta, timezone
        from src.adapters.cloud.actuators.water_pump import WaterPumpController

        pump = object.__new__(WaterPumpController)
        pump.feed_key, pump.water_rate = "water_pump", 0.1
        pump.redis_client, pump.redis_state_key = MagicMock(), "pump:state"

        class SlowState(dict):
            def __setitem__(self, key, value):
                super().__setitem__(key, value)
                if key == "total_runtime_seconds":  # nới rộng khoảng giữa "đã cộng" và "ghi start_time = None"
                    time.sleep(0.01)
        pump._current_state = SlowState(is_on=True, start_time=datetime.now(timezone.utc) - timedelta(seconds=100),
                                        scheduled_stop_time=None, total_runtime_seconds=0.0, total_water_used=0.0)
        barrier = threading.Barrier(8)
        first = threading.local()

        def device_state(_feed_key):
            if not getattr(first, "seen", False):  # cả 8 luồng cùng thấy "lệch" rồi mới đi tiếp
                first.seen = True
                barrier.wait(timeout=5)
            return False
        pump.actuator = MagicMock()
        pump.actuator.get_actuator_state.side_effect = device_state

        threads = [threading.Thread(target=pump._sync_state_with_device) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertFalse(pump._current_state["is_on"])
        self.assertAlmostEqual(pump._current_state["total_runtime_seconds"], 100, delta=2)


if __name__ == '__main__':
    unittest.main()
