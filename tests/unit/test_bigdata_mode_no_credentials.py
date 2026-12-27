"""Offline checks: core chạy chỉ với Redis (không credentials cloud), adapter Big Data và kho tài liệu Redis."""
import asyncio
import json
import pathlib
import sys
import unittest
from unittest.mock import MagicMock, patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

from src.infrastructure.database import connections
from src.infrastructure.database.redis_document_store import HISTORY_KEEP, RedisDocumentStore
from src.adapters.bigdata.device_adapter import BigDataDeviceAdapter
from src.infrastructure.factory import OLD_SENSOR_DATA_KEY, ServiceFactory


class MemoryRedis:
    def __init__(self):
        self.values = {}
        self.expiries = {}

    def get(self, key):
        return self.values.get(key)

    def pipeline(self):
        return MemoryPipeline(self)


class MemoryPipeline:
    def __init__(self, redis):
        self.redis = redis
        self.pending = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def watch(self, key):
        pass

    def get(self, key):
        return self.redis.get(key)

    def multi(self):
        pass

    def set(self, key, value, ex=None):
        self.pending[key] = value
        if ex is not None:
            self.redis.expiries[key] = ex

    def execute(self):
        self.redis.values.update(self.pending)


class BigDataNoCredentialsTest(unittest.TestCase):
    def setUp(self):
        ServiceFactory._instance = None
        self.addCleanup(setattr, ServiceFactory, '_instance', None)

    def test_factory_uses_redis_store_and_bigdata_adapter_without_cloud_sdks(self):
        with patch.object(connections, 'redis_client', None), \
             patch.object(connections, 'init_redis_connection', return_value=MagicMock()), \
             patch.object(connections, 'get_redis_client', return_value=MagicMock()):
            asyncio.run(connections.init_database_connections())
            factory = ServiceFactory()
            self.assertIsInstance(factory.create_document_store('test'), RedisDocumentStore)
            self.assertIsInstance(factory.create_sensor_source(), BigDataDeviceAdapter)
            self.assertIs(factory.create_actuator_gateway(), factory.create_sensor_source())
        # Chế độ legacy Adafruit IO/Firebase đã bỏ: core không được nạp SDK cloud nào.
        self.assertFalse({'firebase_admin', 'Adafruit_IO'} & {m.split('.')[0] for m in sys.modules})

    def test_hierarchical_store_and_history(self):
        client = MagicMock(redis=MemoryRedis())
        with patch.object(connections, 'get_redis_client', return_value=client):
            root = RedisDocumentStore()
            child = RedisDocumentStore('config')
            root.set('config', {'enabled': True, 'nested': {'a': 1}})
            child.update('', {'nested/b': 2})
            self.assertEqual(root.get('config'), {'enabled': True, 'nested': {'a': 1, 'b': 2}})
            child.delete('nested/a')
            self.assertEqual(root.get('config/nested'), {'b': 2})
            first = root.push('schedules', {'name': 'first'})
            second = root.push('schedules', {'name': 'second'})
            self.assertEqual(root.get('schedules'), {first: {'name': 'first'}, second: {'name': 'second'}})
            root.delete('schedules')
            self.assertIsNone(root.get('schedules/' + first))
            root.store_irrigation_event({'timestamp': '2026-01-01', 'duration': 5})
            self.assertEqual(root.get_irrigation_history(1)[0]['duration'], 5)
            self.assertEqual(root.get_irrigation_history(0), [])

    def test_histories_keep_only_the_newest_entries(self):
        store = RedisDocumentStore('decisions', redis_client=MagicMock(redis=MemoryRedis()))
        ids = [store.push('history', {'n': n}, keep=3) for n in range(5)]
        self.assertEqual(store.get('history'), {ids[n]: {'n': n} for n in (2, 3, 4)})
        for n in range(HISTORY_KEEP + 5):
            store.store_irrigation_event({'timestamp': f'{n:04d}'})
        self.assertEqual(len(store.get('irrigation_events')), HISTORY_KEEP)
        self.assertEqual(store.get_irrigation_history(1)[0]['timestamp'], f'{HISTORY_KEEP + 4:04d}')

    def test_startup_moves_old_sensor_copies_out_of_the_shared_document(self):
        """Mọi lần đọc kho (cả GET /zones) tải nguyên cây JSON, nên bản chép cảm biến cũ phải nằm ngoài cây."""
        redis = MemoryRedis()
        old = {'sensor_data': {'temperature': {'1': {'value': 27.5}}}}
        rest = {'greenhouse_registry': {'greenhouses': {'gh01': {'name': 'Nhà 1'}}}, 'config': {'a': 1}}
        redis.values[RedisDocumentStore.KEY] = json.dumps({'sensor_data': old, **rest})
        factory = ServiceFactory()
        factory.override('document_store:', RedisDocumentStore(redis_client=MagicMock(redis=redis)))
        for _ in range(2):  # lần khởi động sau không còn gì để chuyển, không được ghi đè bản đã cất
            factory._move_out_old_sensor_data()
            self.assertEqual(json.loads(redis.values[RedisDocumentStore.KEY]), rest)
            self.assertEqual(json.loads(redis.values[OLD_SENSOR_DATA_KEY]), old)
        self.assertEqual(redis.expiries, {OLD_SENSOR_DATA_KEY: 30 * 86400})

    def test_startup_survives_a_store_error(self):
        factory = ServiceFactory()
        factory.override('document_store:', MagicMock(move_out=MagicMock(side_effect=ConnectionError('redis'))))
        factory._move_out_old_sensor_data()

    def test_adapter_reads_hash_and_never_fakes_commands_or_values(self):
        redis = MagicMock()
        with patch.object(connections, 'get_redis_client', return_value=redis):
            adapter = BigDataDeviceAdapter()
            redis.redis.hgetall.return_value = {}
            self.assertIsNone(adapter.get_last_data('temperature'))
            redis.redis.hgetall.return_value = {'value': '0', 'event_time': '2026-01-01T00:00:00Z', 'quality': 'valid'}
            self.assertEqual(float(adapter.get_last_data('temperature')['value']), 0.0)
            adapter.get_last_data('water_level')
            redis.redis.hgetall.assert_called_with('gh:gh01:water_level:latest')
            redis.redis.hgetall.return_value['quality'] = 'invalid'
            self.assertIsNone(adapter.get_last_data('temperature'))
            redis.redis.hget.return_value = None
            self.assertIsNone(adapter.get_actuator_state())
            self.assertFalse(adapter.turn_actuator_on())
            redis.redis.set.assert_not_called()

    def _bigdata_factory(self, redis):
        """Factory thật với Redis giả."""
        factory = ServiceFactory()
        factory.override('redis_client', redis)
        return factory

    def test_lifecycle_starts_with_redis_only(self):
        import main
        redis = MagicMock()
        factory = self._bigdata_factory(redis)
        data_manager = MagicMock()
        irrigation = MagicMock()
        irrigation.start_system.return_value = {'success': True}
        irrigation.stop_system.return_value = {'success': True}

        async def run_lifecycle():
            async with main.lifespan(MagicMock()):
                pass

        with patch.object(main, 'init_database_connections', new_callable=unittest.mock.AsyncMock), \
             patch.object(connections, 'get_redis_client', return_value=redis), \
             patch.object(main, 'get_service_factory', return_value=factory), \
             patch.object(main, 'register_routes'), \
             patch.object(main, 'DataManager', return_value=data_manager), \
             patch.object(main, 'IrrigationManager', return_value=irrigation):
            asyncio.run(run_lifecycle())
        self.assertIsInstance(factory.create_sensor_source(), BigDataDeviceAdapter)
        data_manager.start_background_collection.assert_called_once()
        irrigation.stop_system.assert_called_once()

    def _health(self, factory, readings):
        import main
        data_manager = MagicMock()
        data_manager.get_latest_readings.return_value = readings
        irrigation = MagicMock()
        irrigation.get_system_status.return_value = {
            'pump': {'is_on': False}, 'auto_irrigation': {'enabled': False},
            'scheduler': {'schedules_count': 0},
        }
        with patch.object(main, 'get_service_factory', return_value=factory), \
             patch.object(main, 'DataManager', return_value=data_manager), \
             patch.object(main, 'IrrigationManager', return_value=irrigation):
            return main.health_check()  # hàm thường: chạy trong threadpool của FastAPI

    def test_health_reports_redis_failure(self):
        redis = MagicMock()
        redis.redis.ping.side_effect = ConnectionError('offline')
        response = self._health(self._bigdata_factory(redis), {})
        self.assertEqual(response.status_code, 503)
        payload = json.loads(response.body)
        self.assertEqual(payload['status'], 'unhealthy')
        self.assertEqual(payload['connections'], {'data_source': 'bigdata', 'redis': 'error'})

    def test_bigdata_ready_without_telemetry_is_warning_not_failure(self):
        redis = MagicMock()
        redis.redis.ping.return_value = True
        payload = self._health(self._bigdata_factory(redis), {})
        self.assertEqual(payload['status'], 'healthy')
        self.assertEqual(payload['sensors']['status'], 'warning')
        self.assertEqual(payload['connections'], {'data_source': 'bigdata', 'redis': 'ok'})

    def test_liveness_does_not_touch_dependencies(self):
        import main
        with patch.object(main, 'get_service_factory', side_effect=AssertionError('dependency touched')):
            self.assertEqual(asyncio.run(main.liveness())['status'], 'alive')


if __name__ == '__main__':
    unittest.main()
