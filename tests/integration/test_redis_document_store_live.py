"""RedisDocumentStore trên Redis THẬT (live). Mặc định bị skip.

Chạy với một Redis dùng riêng cho test (test sẽ DỌN key của chính nó, không FLUSHDB):

    docker run -d --rm --name core-ops-redis-test -p 127.0.0.1:16379:6379 \
        redis:7-alpine redis-server --appendonly yes --appendfsync always
    REDIS_TEST_URL=redis://127.0.0.1:16379/15 \
        python3 -m unittest discover -s tests/integration -v

Không trỏ vào Redis của người dùng/stack đang chạy: test ghi và xóa
``core:document_store:v1`` và ``gh:itest:*``.
"""
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

REDIS_URL = os.getenv('REDIS_TEST_URL')

if REDIS_URL:
    import redis
    from src.adapters.bigdata.redis_latest_repository import RedisLatestRepository
    from src.adapters.cloud.adafruit.bigdata_adapter import BigDataAdafruitAdapter
    from src.infrastructure.database import connections
    from src.core.control.scheduling.scheduler import IrrigationScheduler
    from src.infrastructure.database.redis_document_store import RedisDocumentStore
    from src.infrastructure.database.redis_document_store_backup import restore_document, write_backup


@unittest.skipUnless(REDIS_URL, 'Đặt REDIS_TEST_URL để chạy test live (xem docstring)')
class RedisDocumentStoreLiveTest(unittest.TestCase):
    def setUp(self):
        self.raw = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        self.raw.ping()
        self.client = SimpleNamespace(redis=self.raw)
        patcher = patch.object(connections, 'get_redis_client', return_value=self.client)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._cleanup()
        self.addCleanup(self._cleanup)
        self.store = RedisDocumentStore('itest')

    def _cleanup(self):
        self.raw.delete(RedisDocumentStore.KEY)
        for pattern in ('gh:itest:*', 'itest-schedule:*'):
            for key in self.raw.scan_iter(pattern):
                self.raw.delete(key)

    def _run_threads(self, target, count):
        errors = []

        def guarded(index):
            try:
                target(index)
            except Exception as exc:  # noqa: BLE001 - báo lại sau khi join
                errors.append(exc)

        threads = [threading.Thread(target=guarded, args=(i,)) for i in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        self.assertFalse(any(thread.is_alive() for thread in threads), 'thread kẹt (WATCH livelock?)')
        self.assertEqual(errors, [])

    def test_concurrent_push_loses_nothing(self):
        per_thread, threads = 25, 8

        def work(index):
            for n in range(per_thread):
                self.store.push('schedules', {'thread': index, 'n': n})

        self._run_threads(work, threads)
        rows = self.store.get('schedules')
        self.assertEqual(len(rows), per_thread * threads)
        self.assertEqual({(r['thread'], r['n']) for r in rows.values()},
                         {(t, n) for t in range(threads) for n in range(per_thread)})

    def test_concurrent_updates_to_different_children_are_all_kept(self):
        def work(index):
            self.store.update('config', {f'key{index}': index})

        self._run_threads(work, 16)
        self.assertEqual(self.store.get('config'), {f'key{i}': i for i in range(16)})

    def test_key_has_no_ttl_so_schedules_are_not_cache(self):
        self.store.set('schedules', {'s1': {'name': 'x'}})
        self.assertEqual(self.raw.ttl(RedisDocumentStore.KEY), -1)

    def test_scheduler_workers_share_real_redis_claims(self):
        client = SimpleNamespace(redis=self.raw)
        client.get = lambda key, default=None: (
            json.loads(self.raw.get(key)) if self.raw.get(key) is not None else default)
        client.set = lambda key, value, expire=None: self.raw.set(
            key, json.dumps(value) if isinstance(value, (dict, list)) else value, ex=expire)
        config = SimpleNamespace(get=lambda key, default=None: default,
                                 get_interval=lambda name, default=60: default)
        pump = MagicMock()
        pump.get_status.return_value = {'is_on': False}
        pump.turn_on.return_value = {'success': True, 'message': 'accepted'}
        store = RedisDocumentStore('itest-scheduler-store')
        now = datetime.now()
        workers = []
        for _ in range(2):
            IrrigationScheduler._instance = None
            worker = IrrigationScheduler(store, client, pump, config)
            worker.redis_key_prefix = 'itest-schedule:'
            worker.worker_lock_key = 'itest-schedule:worker-check-lock'
            workers.append(worker)
        self.addCleanup(setattr, IrrigationScheduler, '_instance', None)
        workers[0].add_schedule({'name': 'shared', 'days': [now.strftime('%A').lower()],
                                 'start_time': now.strftime('%H:%M'), 'duration': 60})
        for worker in workers:
            worker.load_schedules()
        workers[0].check_schedules()
        second = workers[1].check_schedules()
        repeated = workers[0].check_schedules()
        self.assertEqual(second['actions_taken'][0]['skipped'], 'already_claimed')
        self.assertEqual(repeated['actions_taken'][0]['skipped'], 'already_claimed')
        pump.turn_on.assert_called_once()

    def test_document_backup_restore_is_checked_and_non_destructive_by_default(self):
        self.store.set('schedules', {'s1': {'name': 'morning'}})
        with tempfile.TemporaryDirectory() as directory:
            output = pathlib.Path(directory) / 'document.json'
            payload = write_backup(self.raw, output)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                write_backup(self.raw, output)
            with self.assertRaisesRegex(RuntimeError, 'đang có dữ liệu'):
                restore_document(self.raw, payload)
            self.store.set('config', {'enabled': True})
            restored = restore_document(self.raw, payload, overwrite=True)
            self.assertEqual(restored, {'itest': {'schedules': {'s1': {'name': 'morning'}}}})
            self.assertIsNone(self.store.get('config'))
            tampered = {**payload, 'document': {'unexpected': True}}
            with self.assertRaisesRegex(ValueError, 'Checksum'):
                restore_document(self.raw, tampered, overwrite=True)

    def test_adapter_reads_real_hashes_and_pump_state(self):
        self.raw.hset('gh:itest:z:z1:latest:temperature', mapping={
            'event_time': datetime.now(timezone.utc).isoformat(), 'value': '24.5',
            'unit': '°C', 'status': 'normal', 'quality': 'valid', 'message_id': 'itest-1'})
        self.raw.hset('gh:itest:z:z1:actuator:pump:state', mapping={'state': 'on', 'command_id': 'c1'})
        adapter = BigDataAdafruitAdapter(RedisLatestRepository(lambda: self.raw), 'itest', 'z1')
        self.assertEqual(adapter.get_last_data('temperature')['value'], '24.5')
        self.assertTrue(adapter.get_actuator_state())
        self.assertTrue(adapter.check_connection())
        self.assertIsNone(adapter.get_last_data('co2'))  # chưa có dữ liệu → None, không phải 0
        self.assertFalse(adapter.turn_actuator_on())      # chưa có command pipeline → từ chối


if __name__ == '__main__':
    unittest.main()
