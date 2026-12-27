"""Unit test quản lý nhà kính/khu vực (GreenhouseRegistry, API admin RBAC, đồng bộ MQTT, scheduler)."""
from __future__ import annotations

import json
import os
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.greenhouse_registry import (  # noqa: E402
    GreenhouseRegistry,
    RegistryConflict,
    RegistryError,
    RegistryNotFound,
    RegistryStale,
)
from src.adapters.bigdata.redis_latest_repository import read_active_zones  # noqa: E402
from src.adapters.bigdata.topology_sync import TOPOLOGY_TOPIC, sync_topology  # noqa: E402
from src.core.control.scheduling.scheduler import IrrigationScheduler  # noqa: E402
from src.infrastructure.database.redis_document_store import RedisDocumentStore  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 23, 15, 0, 0, tzinfo=UTC)
VN = timezone(timedelta(hours=7))


class InMemoryRedis:
    """Giả lập tối thiểu của redis.Redis cho RedisDocumentStore + active_zones + latest hashes."""

    def __init__(self, active_sets=None, hashes=None):
        self.kv = {}
        self.sets = {k: set(v) for k, v in (active_sets or {}).items()}
        self.hashes = {k: dict(v) for k, v in (hashes or {}).items()}
        self.round_trips = 0

    def get(self, key):
        return self.kv.get(key)

    def set(self, key, value, nx=False, ex=None, px=None):
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    def eval(self, _script, _numkeys, key, token):
        if self.kv.get(key) == token:
            self.kv.pop(key, None)
            return 1
        return 0

    def scan_iter(self, match, count=None):
        raise AssertionError("SCAN duyệt mọi key của Redis, không dùng trong đường xử lý request")

    def smembers(self, key):
        return set(self.sets.get(key, set()))

    def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    def pipeline(self, transaction=True):
        parent = self
        ops = []

        class Pipe:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def watch(self, _key):
                return True

            def get(self, key):
                return parent.get(key)

            def multi(self):
                return True

            def set(self, key, value):
                ops.append(("set", key, value))
                return self

            def hget(self, key, field):
                ops.append(("hget", key, field))
                return self

            def smembers(self, key):
                ops.append(("smembers", key))
                return self

            def execute(self):
                parent.round_trips += 1
                results = []
                for op in ops:
                    if op[0] == "set":
                        parent.kv[op[1]] = op[2]
                        results.append(True)
                    elif op[0] == "smembers":
                        results.append(parent.smembers(op[1]))
                    else:
                        results.append(parent.hget(op[1], op[2]))
                ops.clear()
                return results

        return Pipe()


def make_client(raw_redis):
    return SimpleNamespace(redis=raw_redis, get=raw_redis.get, set=raw_redis.set)


class GreenhouseRegistryTest(unittest.TestCase):
    def setUp(self):
        fresh = NOW.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        hashes = {"gh:gh01:water_level:latest": {"value": "82.5", "event_time": fresh}}
        for gh in ("gh01", "gh02", "gh03"):
            for z in ("z1", "z2", "z3", "z4"):
                hashes[f"gh:{gh}:z:{z}:latest:temperature"] = {"event_time": fresh, "source": "simulator"}
        hashes["gh:gh01:z:z2:latest:temperature"] = {"event_time": "2026-01-01T00:00:00.000Z", "source": "simulator"}
        self.redis = InMemoryRedis(
            active_sets={
                "gh:gh01:active_zones": ["z1", "z2", "z3", "z4"],
                "gh:gh02:active_zones": ["z1", "z2", "z3", "z4"],
                "gh:gh03:active_zones": ["z1", "z2", "z3", "z4"],
            },
            hashes=hashes,
        )
        self.client = make_client(self.redis)
        self.registry = GreenhouseRegistry(redis_client=self.client, clock=lambda: NOW)

    def test_overview_does_not_scan_redis(self):
        # SCAN duyệt mọi key: Redis ở xa thì GET /zones từng mất 13 s (10 key/lượt), rồi 0,8 s (1000 key/lượt).
        # `scan_iter` của Redis giả ném lỗi; các set đọc trong một pipeline, giá trị mới nhất trong một pipeline nữa.
        body = self.registry.build_merged_overview(self.redis, now=NOW, zone_stale_after_s=15, zone_sensors=["temperature"])
        self.assertEqual([g["greenhouse_id"] for g in body["greenhouses"]], ["gh01", "gh02", "gh03"])
        self.assertEqual(self.redis.round_trips, 2)

    def test_active_zones_keep_every_valid_greenhouse_id(self):
        self.redis.sets = {"gh:gh99:active_zones": {"z2", "z10"}, "gh:gh00:active_zones": {"z1"},
                           "gh:gh05:active_zones": set(), "gh:gh100:active_zones": {"z1"}}  # gh100 sai định dạng ghNN
        self.assertEqual(read_active_zones(self.redis), {"gh00": {"z1"}, "gh99": {"z2", "z10"}})
        self.assertEqual(list(read_active_zones(self.redis)), ["gh00", "gh99"])

    def test_demo_flow_create_zone_waiting_then_online(self):
        zone = self.registry.create_zone("gh01", zone_id="z5", name="Vườn cà chua", crop_type="Cà chua")
        self.assertEqual((zone["greenhouse_id"], zone["zone_id"], zone["paused"]), ("gh01", "z5", False))

        # Chưa có telemetry → 13 khu vực, gh01/z5 chờ kết nối, không bị ghi vào gh:gh01:active_zones.
        self.assertNotIn("z5", self.redis.sets["gh:gh01:active_zones"])
        overview = self.registry.build_merged_overview(
            self.redis, now=NOW, zone_stale_after_s=15, zone_sensors=["temperature"], water_level_stale_after_s=30,
        )
        self.assertEqual(overview["summary"]["total_zones"], 13)
        self.assertEqual(overview["summary"]["waiting_zones"], 1)
        gh01 = next(g for g in overview["greenhouses"] if g["greenhouse_id"] == "gh01")
        self.assertEqual(gh01["water_level"]["value"], 82.5)
        self.assertFalse(gh01["water_level"]["is_stale"])
        z5 = next(z for z in gh01["zones"] if z["zone_id"] == "z5")
        self.assertEqual((z5["connection_status"], z5["last_seen"], z5["is_stale"]), ("waiting", None, True))
        self.assertEqual((z5["name"], z5["crop_type"], z5["in_baseline"]), ("Vườn cà chua", "Cà chua", False))

        # Simulator phát dữ liệu → Spark Q5 cập nhật active_zones & latest → z5 chuyển sang online.
        fresh = NOW.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        self.redis.sets["gh:gh01:active_zones"].add("z5")
        self.redis.hashes["gh:gh01:z:z5:latest:temperature"] = {"event_time": fresh, "source": "simulator"}
        overview2 = self.registry.build_merged_overview(
            self.redis, now=NOW, zone_stale_after_s=15, zone_sensors=["temperature"], water_level_stale_after_s=30,
        )
        z5_live = next(
            z for g in overview2["greenhouses"] if g["greenhouse_id"] == "gh01" for z in g["zones"] if z["zone_id"] == "z5"
        )
        self.assertEqual((z5_live["connection_status"], z5_live["source"], z5_live["is_stale"]), ("online", "simulator", False))
        self.assertEqual(overview2["summary"]["waiting_zones"], 0)

    def test_create_greenhouse_auto_id_and_duplicate_conflict(self):
        gh = self.registry.create_greenhouse(name="Nhà kính dưa lưới", description="Khu phía Bắc")
        self.assertEqual(gh["greenhouse_id"], "gh04")
        with self.assertRaises(RegistryConflict):
            self.registry.create_greenhouse(greenhouse_id="gh04", name="Trùng")
        with self.assertRaises(RegistryConflict):
            self.registry.create_greenhouse(greenhouse_id="gh01", name="Trùng baseline")
        with self.assertRaises(RegistryError):
            self.registry.create_greenhouse(greenhouse_id="bad")
        with self.assertRaises(RegistryNotFound):
            self.registry.create_zone("gh09", name="Chưa có nhà kính")

    def test_revision_counts_saves_and_a_stale_form_is_rejected(self):
        # Hai admin mở cùng một form (phiên bản 1); người lưu sau nhận RegistryStale thay vì ghi đè.
        zone = self.registry.create_zone("gh01", zone_id="z5", name="Vườn cà chua")
        self.assertEqual(zone["revision"], 1)
        first, _ = self.registry.update_zone("gh01", "z5", name="Của A", expected_revision=1)
        self.assertEqual(first["revision"], 2)
        with self.assertRaises(RegistryStale):
            self.registry.update_zone("gh01", "z5", notes="Của B", expected_revision=1)
        stored = self.registry.raw_tree()["greenhouses"]["gh01"]["zones"]["z5"]
        self.assertEqual((stored["name"], stored["notes"], stored["revision"]), ("Của A", "", 2))
        # Không gửi expected_revision (client cũ): vẫn lưu được, chỉ trường được gửi thay đổi.
        unchecked, _ = self.registry.update_zone("gh01", "z5", notes="Của B")
        self.assertEqual((unchecked["name"], unchecked["notes"], unchecked["revision"]), ("Của A", "Của B", 3))

        # Zone/nhà kính chỉ có trong catalog là phiên bản 0; tạo ngầm nhà kính không tăng phiên bản của nó.
        self.registry.update_zone("gh02", "z1", notes="x", expected_revision=0)
        with self.assertRaises(RegistryStale):
            self.registry.update_zone("gh02", "z1", notes="y", expected_revision=0)
        house = self.registry.update_greenhouse("gh02", name="Nhà 2", expected_revision=0)
        self.assertEqual(house["revision"], 1)
        with self.assertRaises(RegistryStale):
            self.registry.update_greenhouse("gh02", name="Nhà 2 cũ", expected_revision=0)

        overview = self.registry.build_merged_overview(
            self.redis, now=NOW, zone_stale_after_s=15, zone_sensors=["temperature"])
        houses = {g["greenhouse_id"]: g for g in overview["greenhouses"]}
        zones = {z["zone_id"]: z for z in houses["gh01"]["zones"]}
        self.assertEqual((houses["gh01"]["revision"], houses["gh02"]["revision"], houses["gh03"]["revision"]),
                         (0, 1, 0))
        self.assertEqual((zones["z5"]["revision"], zones["z1"]["revision"]), (3, 0))

    def test_pause_resume_and_topology_sync_payload(self):
        self.registry.create_zone("gh01", zone_id="z5", name="Vườn cà chua", crop_type="Cà chua")
        updated, changed = self.registry.update_zone("gh01", "z2", name="Luống dưa", paused=True)
        self.assertTrue(changed)
        self.assertTrue(updated["paused"])
        payload = self.registry.build_topology_sync_payload()
        self.assertEqual(
            payload["greenhouses"],
            [{"greenhouse_id": "gh01", "zones": [{"zone_id": "z2", "paused": True}, {"zone_id": "z5", "paused": False}]}],
        )

        # Resume zone baseline → biến mất khỏi danh sách paused của snapshot.
        _, changed_again = self.registry.update_zone("gh01", "z2", paused=False)
        self.assertTrue(changed_again)
        payload2 = self.registry.build_topology_sync_payload()
        self.assertEqual(
            payload2["greenhouses"],
            [{"greenhouse_id": "gh01", "zones": [{"zone_id": "z5", "paused": False}]}],
        )

    def test_sync_topology_handles_disabled_and_broker_failure(self):
        self.registry.create_greenhouse(greenhouse_id="gh04", name="Nhà kính 4")
        with patch.dict(os.environ, {"SIM_TOPOLOGY_SYNC": "false"}):
            res = sync_topology(self.registry)
            self.assertEqual((res["status"], res["topic"]), ("skipped", TOPOLOGY_TOPIC))
        with patch.dict(os.environ, {"SIM_TOPOLOGY_SYNC": "true"}), \
                patch("src.adapters.bigdata.topology_sync.publish_topology_config", side_effect=OSError("down")):
            res = sync_topology(self.registry)
            self.assertEqual(res["status"], "failed")
        with patch.dict(os.environ, {"SIM_TOPOLOGY_SYNC": "true"}), \
                patch("src.adapters.bigdata.topology_sync.publish_topology_config") as pub:
            res = sync_topology(self.registry)
            self.assertEqual(res["status"], "synced")
            pub.assert_called_once()
            self.assertEqual(pub.call_args.args[0]["greenhouses"], [{"greenhouse_id": "gh04", "zones": []}])

    def test_scheduler_accepts_registered_zone_and_skips_paused(self):
        IrrigationScheduler._instance = None
        self.addCleanup(setattr, IrrigationScheduler, "_instance", None)
        self.registry.create_zone("gh01", zone_id="z5", name="Vườn cà chua", crop_type="Cà chua")
        commands = MagicMock()
        commands.send.return_value = {"command_id": "cmd-1", "status": "pending"}
        store = RedisDocumentStore("scheduling", redis_client=self.client)
        scheduler = IrrigationScheduler(
            document_store=store,
            redis_client=self.client,
            pump_controller=MagicMock(),
            config=SimpleNamespace(get=lambda _k, d=None: d, get_interval=lambda _n, d=60: d),
            command_service_provider=lambda: commands,
            greenhouse_registry_provider=lambda: self.registry,
        )
        added = scheduler.add_schedule({
            "name": "Tưới cà chua",
            "greenhouse_id": "gh01",
            "zone_id": "z5",
            "days": ["wednesday"],
            "start_time": "22:00",
            "duration": 180,
        })
        self.assertTrue(added["success"], added)
        self.registry.update_zone("gh01", "z5", paused=True)
        run_paused = scheduler.check_schedules(datetime(2026, 12, 23, 22, 0, 10, tzinfo=VN))
        self.assertEqual(run_paused["actions_taken"][0]["skipped"], "zone_paused")
        commands.send.assert_not_called()

        self.registry.update_zone("gh01", "z5", paused=False)
        run_active = scheduler.check_schedules(datetime(2026, 12, 23, 22, 0, 15, tzinfo=VN))
        self.assertTrue(run_active["actions_taken"][0]["success"])
        commands.send.assert_called_once()


class GreenhouseRoutesTest(unittest.TestCase):
    def setUp(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi chưa cài")
        from src.api.routes import greenhouse_routes
        from src.infrastructure import get_service_factory

        self.routes = greenhouse_routes
        self.factory = get_service_factory()
        self.saved = dict(self.factory.services)
        fresh = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        hashes = {}
        for gh in ("gh01", "gh02", "gh03"):
            for z in ("z1", "z2", "z3", "z4"):
                hashes[f"gh:{gh}:z:{z}:latest:temperature"] = {"event_time": fresh, "source": "simulator"}
        self.redis = InMemoryRedis(
            active_sets={
                "gh:gh01:active_zones": ["z1", "z2", "z3", "z4"],
                "gh:gh02:active_zones": ["z1", "z2", "z3", "z4"],
                "gh:gh03:active_zones": ["z1", "z2", "z3", "z4"],
            },
            hashes=hashes,
        )
        self.client_obj = make_client(self.redis)
        self.factory.override("redis_client", self.client_obj)
        app = FastAPI()
        app.include_router(greenhouse_routes.router, prefix="/api/greenhouses")
        self.http = TestClient(app)
        self.env = patch.dict(os.environ, {"CORE_GATEWAY_SECRET": "test-gw-secret", "SIM_TOPOLOGY_SYNC": "true"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def tearDown(self):
        self.factory.services.clear()
        self.factory.services.update(self.saved)

    def _headers(self, role):
        return {
            "X-Gateway-Auth-Secret": "test-gw-secret",
            "X-Auth-User-ID": "u-1",
            "X-Auth-User-Role": role,
        }

    def test_mutations_require_admin(self):
        self.assertEqual(self.http.post("/api/greenhouses", json={"name": "A"}).status_code, 401)
        self.assertEqual(
            self.http.post("/api/greenhouses", json={"name": "A"}, headers=self._headers("manager")).status_code,
            403,
        )
        self.assertEqual(
            self.http.post(
                "/api/greenhouses/gh01/zones",
                json={"zone_id": "z5", "name": "Vườn cà chua"},
                headers=self._headers("user"),
            ).status_code,
            403,
        )
        self.assertEqual(
            self.http.post("/api/greenhouses/sync-simulator", headers=self._headers("manager")).status_code,
            403,
        )

    def test_admin_crud_and_sync(self):
        with patch.object(self.routes, "sync_topology", return_value={"status": "synced", "topic": TOPOLOGY_TOPIC}) as sync_mock:
            created = self.http.post(
                "/api/greenhouses/gh01/zones",
                json={"zone_id": "z5", "name": "Vườn cà chua", "crop_type": "Cà chua"},
                headers=self._headers("admin"),
            )
            self.assertEqual(created.status_code, 201)
            self.assertEqual(created.json()["zone"]["zone_id"], "z5")
            self.assertEqual(created.json()["simulator_sync"]["status"], "synced")
            sync_mock.assert_called_once()

            listed = self.http.get("/api/greenhouses").json()
            self.assertEqual(listed["summary"]["total_zones"], 13)
            self.assertEqual(listed["summary"]["waiting_zones"], 1)

            # Sửa metadata (không đổi paused) không cần đẩy lại MQTT; tạm ngừng thì đẩy lại.
            sync_mock.reset_mock()
            edited = self.http.patch(
                "/api/greenhouses/gh01/zones/z5",
                json={"name": "Vườn cà chua bi", "crop_type": "Cà chua bi"},
                headers=self._headers("admin"),
            )
            self.assertEqual(edited.status_code, 200)
            self.assertEqual(edited.json()["zone"]["name"], "Vườn cà chua bi")
            sync_mock.assert_not_called()

            paused = self.http.patch(
                "/api/greenhouses/gh01/zones/z5",
                json={"paused": True},
                headers=self._headers("admin"),
            )
            self.assertEqual(paused.status_code, 200)
            self.assertTrue(paused.json()["zone"]["paused"])
            sync_mock.assert_called_once()

            stale = self.http.patch(
                "/api/greenhouses/gh01/zones/z5",
                json={"notes": "Form cũ", "expected_revision": 1},
                headers=self._headers("admin"),
            )
            self.assertEqual(stale.status_code, 409)
            self.assertIn("người khác lưu", stale.json()["detail"])
            listed_z5 = next(z for g in self.http.get("/api/greenhouses").json()["greenhouses"]
                             if g["greenhouse_id"] == "gh01" for z in g["zones"] if z["zone_id"] == "z5")
            self.assertEqual(listed_z5["revision"], 3)
            fresh = self.http.patch(
                "/api/greenhouses/gh01/zones/z5",
                json={"notes": "Form mới", "expected_revision": 3},
                headers=self._headers("admin"),
            )
            self.assertEqual(fresh.status_code, 200)
            self.assertEqual(self.http.patch(
                "/api/greenhouses/gh01/zones/z5", json={"expected_revision": -1}, headers=self._headers("admin"),
            ).status_code, 422)

            dup = self.http.post(
                "/api/greenhouses/gh01/zones",
                json={"zone_id": "z5", "name": "Trùng"},
                headers=self._headers("admin"),
            )
            self.assertEqual(dup.status_code, 409)
