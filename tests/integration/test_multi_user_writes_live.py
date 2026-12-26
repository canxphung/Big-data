"""Nhiều người dùng ghi cùng lúc trên Redis THẬT: không ai ghi đè mất dữ liệu của người khác. Mặc định bị skip.

Mỗi "người dùng" là một luồng có kết nối Redis riêng (như hai request ở hai worker hay hai replica). Một Barrier thả
mọi luồng cùng lúc để các lần đọc–ghi chồng lên nhau. Chạy như test live khác:

    docker run -d --rm --name core-ops-redis-test -p 127.0.0.1:16379:6379 redis:7-alpine
    REDIS_TEST_URL=redis://127.0.0.1:16379/15 \
        python3 -m unittest discover -s tests/integration -p 'test_multi_user_writes_live.py' -v

Test xóa ``core:document_store:v1`` và các key ``cmd:``/``audit:``/``gh:gh98:`` của chính nó, không FLUSHDB.
"""
import os
import pathlib
import sys
import threading
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

REDIS_URL = os.getenv('REDIS_TEST_URL')

if REDIS_URL:
    import redis
    from src.adapters.bigdata.greenhouse_registry import (GreenhouseRegistry, RegistryConflict,
                                                          RegistryStale)
    from src.adapters.bigdata.pump_commands import PumpCommandConflict, PumpCommandService, control_key
    from src.infrastructure.database.redis_document_store import RedisDocumentStore

USERS = 16
TIMEOUT_S = 60


def run_together(calls):
    """Chạy mỗi hàm trong một luồng, thả cùng lúc. Trả [(\"ok\", kết quả) | (\"err\", ngoại lệ)] theo thứ tự."""
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def worker(index, call):
        barrier.wait(TIMEOUT_S)
        try:
            results[index] = ('ok', call())
        except Exception as exc:  # noqa: BLE001 - trả về cho test kiểm
            results[index] = ('err', exc)

    threads = [threading.Thread(target=worker, args=(i, c)) for i, c in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(TIMEOUT_S)
    if any(thread.is_alive() for thread in threads):
        raise AssertionError('luồng kẹt (WATCH livelock?)')
    return results


def oks(results):
    return [value for kind, value in results if kind == 'ok']


def errors(results):
    return [value for kind, value in results if kind == 'err']


@unittest.skipUnless(REDIS_URL, 'Đặt REDIS_TEST_URL để chạy test live (xem docstring)')
class GreenhouseRegistryMultiUserTest(unittest.TestCase):
    """Nhiều admin cùng tạo/sửa nhà kính và khu vực."""

    def setUp(self):
        self.raw = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        self.raw.ping()
        self.raw.delete(RedisDocumentStore.KEY)
        self.addCleanup(self.raw.delete, RedisDocumentStore.KEY)
        self.clients = []
        self.addCleanup(lambda: [c.close() for c in self.clients])

    def admin(self):
        """Một admin = một kết nối Redis riêng và một GreenhouseRegistry riêng, như một request khác."""
        conn = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        self.clients.append(conn)
        return GreenhouseRegistry(redis_client=SimpleNamespace(redis=conn)), conn

    def stored(self):
        return GreenhouseRegistry(redis_client=SimpleNamespace(redis=self.raw)).raw_tree()['greenhouses']

    def test_concurrent_zone_creates_with_auto_id_keep_every_zone(self):
        registry, conn = self.admin()
        registry.create_greenhouse(greenhouse_id='gh40', name='Nhà thử', redis=conn)
        calls = []
        for n in range(USERS):
            reg, c = self.admin()
            calls.append(lambda reg=reg, c=c, n=n: reg.create_zone('gh40', name=f'Khu của admin {n}', redis=c))
        results = run_together(calls)
        self.assertEqual(errors(results), [])
        created = oks(results)
        ids = [z['zone_id'] for z in created]
        self.assertEqual(len(set(ids)), USERS, f'trùng mã zone: {sorted(ids)}')
        zones = self.stored()['gh40']['zones']
        self.assertEqual(sorted(zones), sorted(ids))
        for zone in created:  # mỗi admin thấy đúng bản ghi mình tạo, không bị người khác ghi đè
            self.assertEqual(zones[zone['zone_id']]['name'], zone['name'])

    def test_concurrent_creates_of_one_zone_id_have_one_winner(self):
        registry, conn = self.admin()
        registry.create_greenhouse(greenhouse_id='gh41', redis=conn)
        calls = []
        for n in range(USERS):
            reg, c = self.admin()
            calls.append(lambda reg=reg, c=c, n=n: reg.create_zone('gh41', zone_id='z9', name=f'Admin {n}', redis=c))
        results = run_together(calls)
        winners = oks(results)
        self.assertEqual(len(winners), 1, f'{len(winners)} admin cùng được 201 cho gh41/z9')
        self.assertTrue(all(isinstance(e, RegistryConflict) for e in errors(results)), errors(results))
        self.assertEqual(self.stored()['gh41']['zones']['z9']['name'], winners[0]['name'])

    def test_concurrent_greenhouse_creates_get_distinct_ids(self):
        calls = []
        for n in range(10):
            reg, c = self.admin()
            calls.append(lambda reg=reg, c=c, n=n: reg.create_greenhouse(name=f'Nhà {n}', redis=c))
        results = run_together(calls)
        self.assertEqual(errors(results), [])
        created = oks(results)
        ids = [g['greenhouse_id'] for g in created]
        self.assertEqual(len(set(ids)), 10, f'trùng mã nhà kính: {sorted(ids)}')
        tree = self.stored()
        for record in created:
            self.assertEqual(tree[record['greenhouse_id']]['name'], record['name'])

    def test_rename_greenhouse_while_other_admins_add_zones(self):
        registry, conn = self.admin()
        registry.create_greenhouse(greenhouse_id='gh42', name='Tên cũ', redis=conn)
        calls = []
        for n in range(USERS - 1):
            reg, c = self.admin()
            calls.append(lambda reg=reg, c=c, n=n: reg.create_zone('gh42', name=f'Khu {n}', redis=c))
        reg, c = self.admin()
        calls.append(lambda: reg.update_greenhouse('gh42', name='Tên mới', redis=c))
        results = run_together(calls)
        self.assertEqual(errors(results), [])
        record = self.stored()['gh42']
        self.assertEqual(record['name'], 'Tên mới')
        self.assertEqual(len(record['zones']), USERS - 1, 'đổi tên nhà kính đã xóa mất khu vực vừa tạo')

    def test_edits_to_different_fields_of_one_zone_are_all_kept(self):
        registry, conn = self.admin()
        registry.create_greenhouse(greenhouse_id='gh43', redis=conn)
        registry.create_zone('gh43', zone_id='z1', name='Ban đầu', redis=conn)
        edits = [{'name': 'Tên mới'}, {'crop_type': 'Cà chua'}, {'notes': 'Tưới sáng'}, {'paused': True}]
        calls = []
        for fields in edits:
            reg, c = self.admin()
            calls.append(lambda reg=reg, c=c, fields=fields: reg.update_zone('gh43', 'z1', redis=c, **fields))
        results = run_together(calls)
        self.assertEqual(errors(results), [])
        zone = self.stored()['gh43']['zones']['z1']
        self.assertEqual((zone['name'], zone['crop_type'], zone['notes'], zone['status']),
                         ('Tên mới', 'Cà chua', 'Tưới sáng', 'paused'))
        self.assertEqual(zone['revision'], 1 + len(edits))

    def test_stale_edit_is_rejected_instead_of_overwriting(self):
        registry, conn = self.admin()
        registry.create_greenhouse(greenhouse_id='gh44', redis=conn)
        seen = registry.create_zone('gh44', zone_id='z1', name='Ban đầu', redis=conn)['revision']
        calls = []
        for n in range(USERS):  # mọi admin mở form cùng phiên bản rồi cùng bấm lưu
            reg, c = self.admin()
            calls.append(lambda reg=reg, c=c, n=n: reg.update_zone('gh44', 'z1', name=f'Admin {n}',
                                                                   expected_revision=seen, redis=c))
        results = run_together(calls)
        winners = oks(results)
        self.assertEqual(len(winners), 1, f'{len(winners)} admin cùng lưu đè lên một phiên bản')
        self.assertTrue(all(isinstance(e, RegistryStale) for e in errors(results)), errors(results))
        zone = self.stored()['gh44']['zones']['z1']
        self.assertEqual(zone['name'], winners[0][0]['name'])
        self.assertEqual(zone['revision'], seen + 1)

    def test_first_writes_to_a_catalog_greenhouse_do_not_wipe_each_other(self):
        # gh01 có trong catalog nhưng chưa có bản ghi registry: lần ghi đầu tiên phải tạo bản ghi đúng một lần.
        calls = []
        for n in range(USERS - 2):
            reg, c = self.admin()
            calls.append(lambda reg=reg, c=c, n=n: reg.create_zone('gh01', name=f'Khu thêm {n}', redis=c))
        for zone in ('z1', 'z2'):
            reg, c = self.admin()
            calls.append(lambda reg=reg, c=c, zone=zone: reg.update_zone('gh01', zone, notes=f'ghi chú {zone}',
                                                                         redis=c))
        results = run_together(calls)
        self.assertEqual(errors(results), [])
        zones = self.stored()['gh01']['zones']
        self.assertEqual(len(zones), USERS, f'chỉ còn {sorted(zones)}')
        self.assertEqual(zones['z1']['notes'], 'ghi chú z1')
        self.assertEqual(zones['z2']['notes'], 'ghi chú z2')


@unittest.skipUnless(REDIS_URL, 'Đặt REDIS_TEST_URL để chạy test live (xem docstring)')
class GreenhouseApiMultiUserTest(unittest.TestCase):
    """Qua HTTP: admin lưu form đã cũ nhận 409, form mới nhận 200."""

    def setUp(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest('fastapi chưa cài')
        from src.api.routes import greenhouse_routes
        from src.infrastructure import get_service_factory

        self.raw = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        self.raw.delete(RedisDocumentStore.KEY)
        self.addCleanup(self.raw.delete, RedisDocumentStore.KEY)
        factory = get_service_factory()
        saved = dict(factory.services)
        self.addCleanup(lambda: (factory.services.clear(), factory.services.update(saved)))
        factory.override('redis_client', SimpleNamespace(redis=self.raw, get=self.raw.get, set=self.raw.set))
        app = FastAPI()
        app.include_router(greenhouse_routes.router, prefix='/api/greenhouses')
        self.http = TestClient(app)
        env = patch.dict(os.environ, {'CORE_GATEWAY_SECRET': 'test-gw-secret', 'SIM_TOPOLOGY_SYNC': 'false'})
        env.start()
        self.addCleanup(env.stop)
        self.headers = {'X-Gateway-Auth-Secret': 'test-gw-secret', 'X-Auth-User-ID': 'u-1',
                        'X-Auth-User-Role': 'admin'}

    def listed_zone(self, gh, zone):
        body = self.http.get('/api/greenhouses').json()
        house = next(g for g in body['greenhouses'] if g['greenhouse_id'] == gh)
        return house, next(z for z in house['zones'] if z['zone_id'] == zone)

    def test_stale_form_gets_409_and_keeps_the_other_admins_change(self):
        created = self.http.post('/api/greenhouses/gh01/zones', json={'zone_id': 'z7', 'name': 'Ban đầu'},
                                 headers=self.headers)
        self.assertEqual(created.status_code, 201)
        _, zone = self.listed_zone('gh01', 'z7')
        form_a = form_b = zone['revision']   # hai admin mở form cùng lúc

        first = self.http.patch('/api/greenhouses/gh01/zones/z7',
                                json={'name': 'Của A', 'expected_revision': form_a}, headers=self.headers)
        self.assertEqual(first.status_code, 200)
        second = self.http.patch('/api/greenhouses/gh01/zones/z7',
                                 json={'notes': 'Của B', 'expected_revision': form_b}, headers=self.headers)
        self.assertEqual(second.status_code, 409, second.text)

        _, zone = self.listed_zone('gh01', 'z7')
        self.assertEqual((zone['name'], zone['notes']), ('Của A', None))
        retry = self.http.patch('/api/greenhouses/gh01/zones/z7',
                                json={'notes': 'Của B', 'expected_revision': zone['revision']},
                                headers=self.headers)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual((retry.json()['zone']['name'], retry.json()['zone']['notes']), ('Của A', 'Của B'))

    def test_stale_greenhouse_rename_gets_409(self):
        self.assertEqual(self.http.post('/api/greenhouses', json={'greenhouse_id': 'gh45', 'name': 'Đầu'},
                                        headers=self.headers).status_code, 201)
        house, _ = self.listed_zone_or_house('gh45')
        seen = house['revision']
        ok = self.http.patch('/api/greenhouses/gh45', json={'name': 'A đổi', 'expected_revision': seen},
                             headers=self.headers)
        self.assertEqual(ok.status_code, 200)
        stale = self.http.patch('/api/greenhouses/gh45', json={'name': 'B đổi', 'expected_revision': seen},
                                headers=self.headers)
        self.assertEqual(stale.status_code, 409)
        house, _ = self.listed_zone_or_house('gh45')
        self.assertEqual(house['name'], 'A đổi')

    def listed_zone_or_house(self, gh):
        body = self.http.get('/api/greenhouses').json()
        return next(g for g in body['greenhouses'] if g['greenhouse_id'] == gh), None


class RecordingProducer:
    """Producer Kafka giả: nhận mọi lệnh và xác nhận ngay (an toàn khi gọi từ nhiều luồng)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.sent = []

    def produce(self, topic, key, value, on_delivery):
        with self.lock:
            self.sent.append((topic, key, value))
        on_delivery(None, None)

    def flush(self, _timeout):
        return 0


@unittest.skipUnless(REDIS_URL, 'Đặt REDIS_TEST_URL để chạy test live (xem docstring)')
class PumpCommandMultiUserTest(unittest.TestCase):
    """Nhiều người cùng bấm bơm một zone: mỗi lệnh có bản ghi riêng, quyền điều khiển nhất quán."""

    GH, ZONE = 'gh98', 'z1'

    def setUp(self):
        self.raw = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        self.raw.ping()
        self.command_ids = set()
        self._cleanup()
        self.addCleanup(self._cleanup)
        self.producer = RecordingProducer()

    def _cleanup(self):
        for command_id in self.command_ids:
            self.raw.delete(f'cmd:{command_id}', f'audit:cmd:{command_id}')
            self.raw.zrem('audit:cmd:idx', command_id)
        for key in self.raw.scan_iter(f'gh:{self.GH}:*'):
            self.raw.delete(key)
        for key in self.raw.scan_iter(f'audit:cmd:idx:gh:{self.GH}*'):
            self.raw.delete(key)

    def service(self):
        conn = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        self.addCleanup(conn.close)
        return PumpCommandService(conn, self.producer)

    def test_users_pressing_at_once_each_get_their_own_command(self):
        calls = []
        for n in range(USERS):
            svc = self.service()
            action = 'on' if n % 2 == 0 else 'off'
            calls.append(lambda svc=svc, action=action: svc.send(
                self.GH, self.ZONE, action, duration_s=60 if action == 'on' else None, actor='user',
                audit_source='web', audit_user_id='u-x'))
        results = run_together(calls)
        self.assertEqual(errors(results), [])
        ids = [r['command_id'] for r in oks(results)]
        self.command_ids.update(ids)
        self.assertEqual(len(set(ids)), USERS)
        self.assertEqual(len(self.producer.sent), USERS)
        for command_id in ids:  # không lệnh nào bị lệnh khác ghi đè bản ghi
            self.assertEqual(self.raw.hget(f'cmd:{command_id}', 'command_id'), command_id)
            self.assertTrue(self.raw.exists(f'audit:cmd:{command_id}'))
        holder = self.raw.hget(control_key(self.GH, self.ZONE), 'command_id')
        if holder is not None:  # OFF thủ công cũng giữ quyền; quyền phải thuộc về một lệnh có thật
            self.assertIn(holder, ids)

    def test_same_idempotency_key_from_many_tabs_creates_one_command(self):
        calls = []
        for _ in range(USERS):
            svc = self.service()
            calls.append(lambda svc=svc: svc.send(self.GH, self.ZONE, 'on', duration_s=120, actor='user',
                                                  idempotency_key='click-123'))
        results = run_together(calls)
        self.assertEqual(errors(results), [])
        ids = {r['command_id'] for r in oks(results)}
        self.command_ids.update(ids)
        self.assertEqual(len(ids), 1)
        self.assertEqual(len(self.producer.sent), 1, 'một cú bấm gửi nhiều lệnh xuống bơm')

    def test_user_command_wins_over_schedule_and_auto_racing_at_once(self):
        calls = []
        for actor in ('user', 'schedule', 'auto') * 4:
            svc = self.service()
            calls.append(lambda svc=svc, actor=actor: (actor, svc.send(self.GH, self.ZONE, 'on', duration_s=300,
                                                                       actor=actor)))
        results = run_together(calls)
        self.command_ids.update(r[1]['command_id'] for r in oks(results))
        for exc in errors(results):
            self.assertIsInstance(exc, PumpCommandConflict)
        self.assertEqual(self.raw.hget(control_key(self.GH, self.ZONE), 'actor'), 'user')


if __name__ == '__main__':
    unittest.main()
