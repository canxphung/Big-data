"""Offline checks for Big Data adapter selection and document semantics."""
import asyncio
import json
import pathlib
import sys
import unittest
from unittest.mock import MagicMock, patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

from src.infrastructure.database import connections
from src.infrastructure.database.redis_document_store import RedisDocumentStore
from src.adapters.cloud.adafruit.bigdata_adapter import BigDataAdafruitAdapter
from src.infrastructure.factory import ServiceFactory


class MemoryRedis:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def pipeline(self):
        return MemoryPipeline(self)


class MemoryPipeline:
    def __init__(self, redis):
        self.redis = redis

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

    def set(self, key, value):
        self.pending = (key, value)

    def execute(self):
        self.redis.values[self.pending[0]] = self.pending[1]


class BigDataNoCredentialsTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict('os.environ', {'DATA_SOURCE': 'bigdata', 'FIREBASE_CREDENTIALS_PATH': '',
                                             'ADAFRUIT_IO_USERNAME': '', 'ADAFRUIT_IO_KEY': ''})
        self.env.start()
        self.addCleanup(self.env.stop)
        ServiceFactory._instance = None
        self.addCleanup(setattr, ServiceFactory, '_instance', None)

    def test_factory_and_connection_skip_cloud(self):
        with patch.object(connections, 'redis_client', None), \
             patch.object(connections, 'init_redis_connection', return_value=MagicMock()), \
             patch.object(connections, 'init_firebase_connection', side_effect=AssertionError('Firebase called')), \
             patch.object(connections, 'get_redis_client', return_value=MagicMock()), \
             patch('src.infrastructure.factory.get_firebase_db_reference', side_effect=AssertionError('Firebase called')):
            asyncio.run(connections.init_database_connections())
            factory = ServiceFactory()
            factory.config_loader.get_adafruit_credentials = MagicMock(side_effect=AssertionError('credentials accessed'))
            self.assertIsInstance(factory.create_firebase_client('test'), RedisDocumentStore)
            self.assertIsInstance(factory.create_adafruit_client(), BigDataAdafruitAdapter)

    def test_legacy_does_not_silently_switch_stores(self):
        with patch.dict('os.environ', {'DATA_SOURCE': 'adafruit'}), \
             patch('src.infrastructure.factory.get_firebase_db_reference', side_effect=RuntimeError('missing Firebase')):
            with self.assertRaisesRegex(RuntimeError, 'missing Firebase'):
                ServiceFactory().create_firebase_client()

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

    def test_adapter_reads_hash_and_never_fakes_commands_or_values(self):
        redis = MagicMock()
        with patch.object(connections, 'get_redis_client', return_value=redis):
            adapter = BigDataAdafruitAdapter()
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
        """Factory thật ở mode bigdata với Redis giả; mọi truy cập credentials cloud sẽ nổ."""
        factory = ServiceFactory()
        factory.override('redis_client', redis)
        factory.config_loader.get_adafruit_credentials = MagicMock(side_effect=AssertionError('credentials accessed'))
        return factory

    def test_lifecycle_skips_legacy_feed_initialization(self):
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
             patch('src.infrastructure.factory.get_firebase_db_reference', side_effect=AssertionError('Firebase called')), \
             patch.object(main, 'get_service_factory', return_value=factory), \
             patch.object(main, 'register_routes'), \
             patch.object(main, 'DataManager', return_value=data_manager), \
             patch.object(main, 'IrrigationManager', return_value=irrigation):
            asyncio.run(run_lifecycle())
        self.assertIsInstance(factory.create_sensor_source(), BigDataAdafruitAdapter)
        data_manager.start_background_collection.assert_called_once()
        irrigation.stop_system.assert_called_once()

    def _health(self, factory, readings, mode='bigdata'):
        import main
        data_manager = MagicMock()
        data_manager.get_latest_readings.return_value = readings
        irrigation = MagicMock()
        irrigation.get_system_status.return_value = {
            'pump': {'is_on': False}, 'auto_irrigation': {'enabled': False},
            'scheduler': {'schedules_count': 0},
        }
        with patch.dict('os.environ', {'DATA_SOURCE': mode}), \
             patch.object(main, 'get_service_factory', return_value=factory), \
             patch.object(main, 'DataManager', return_value=data_manager), \
             patch.object(main, 'IrrigationManager', return_value=irrigation):
            return main.health_check()  # hàm thường: chạy trong threadpool của FastAPI

    def test_health_reports_redis_failure_and_skips_cloud(self):
        redis = MagicMock()
        redis.redis.ping.side_effect = ConnectionError('offline')
        response = self._health(self._bigdata_factory(redis), {})
        self.assertEqual(response.status_code, 503)
        payload = json.loads(response.body)
        self.assertEqual(payload['status'], 'unhealthy')
        self.assertEqual(payload['connections']['redis'], 'error')
        self.assertEqual(payload['connections']['adafruit'], 'skipped')

    def test_bigdata_ready_without_telemetry_is_warning_not_failure(self):
        redis = MagicMock()
        redis.redis.ping.return_value = True
        payload = self._health(self._bigdata_factory(redis), {})
        self.assertEqual(payload['status'], 'healthy')
        self.assertEqual(payload['sensors']['status'], 'warning')
        self.assertEqual(payload['connections']['adafruit'], 'skipped')

    def test_legacy_readiness_requires_adafruit(self):
        redis = MagicMock()
        redis.redis.ping.return_value = True
        factory = ServiceFactory()
        factory.override('redis_client', redis)
        device = MagicMock()
        device.check_connection.return_value = False
        factory.override('device_client', device)
        response = self._health(factory, {'light': object()}, mode='adafruit')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(json.loads(response.body)['connections']['adafruit'], 'error')

    def test_liveness_does_not_touch_dependencies(self):
        import main
        with patch.object(main, 'get_service_factory', side_effect=AssertionError('dependency touched')):
            self.assertEqual(asyncio.run(main.liveness())['status'], 'alive')


if __name__ == '__main__':
    unittest.main()
