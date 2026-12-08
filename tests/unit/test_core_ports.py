"""A04-02: ports (SensorSource/ActuatorGateway/DocumentStore/TimeSeriesRepository) và inject.

Chạy offline: không Redis/Firebase/Adafruit thật. Mỗi test đặt lại singleton.
"""
import importlib.util
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.redis_latest_repository import RedisLatestRepository, latest_key
from src.adapters.cloud.actuators.water_pump import WaterPumpController
from src.adapters.cloud.adafruit.bigdata_adapter import BigDataAdafruitAdapter
from src.core.control.irrigation.decision_maker import IrrigationDecisionMaker
from src.core.control.scheduling.scheduler import IrrigationScheduler
from src.core.data.collectors.catalog_collector import CatalogCollector
from src.core.data.collectors.temperature_collector import TemperatureCollector
from src.core.data.data_manager import DataManager, OptimizedDataManager
from src.core.data.models import (
    CatalogSensorReading, EnvironmentSnapshot, SensorStatus, SensorType, TemperatureReading,
)
from src.infrastructure.config.system_config import SystemConfigManager
from src.core.ports import (
    ActuatorGateway,
    DependencyUnavailable,
    DocumentStore,
    SensorSource,
    TimeSeriesRepository,
)
from src.infrastructure.database.firebase_client import FirebaseClient
from src.infrastructure.database.redis_document_store import RedisDocumentStore


class FakeConfig:
    """ConfigLoader tối thiểu: trả default, feed key cố định."""

    def get(self, key, default=None):
        return default

    def get_interval(self, name, default=60):
        return default

    def get_actuator_feed_key(self, name):
        return 'pump-feed'

    def get_sensor_feed_key(self, name):
        return f'{name}-feed'


class MemoryDocumentStore:
    """DocumentStore trong bộ nhớ, đủ cho scheduler/bơm/collector."""

    def __init__(self):
        self.data = {}
        self.events = []
        self.sensor_rows = []

    def get(self, path, default=None):
        return self.data.get(path, default)

    def set(self, path, data):
        self.data[path] = data

    def update(self, path, data):
        self.data.setdefault(path, {}).update(data)

    def push(self, path, data):
        return 'id'

    def delete(self, path):
        self.data.pop(path, None)

    def store_sensor_data(self, sensor_type, data):
        self.sensor_rows.append((sensor_type, data))
        return 'id'

    def get_latest_sensor_data(self, sensor_type, limit=10):
        return []

    def store_irrigation_event(self, event_data):
        self.events.append(event_data)
        return 'id'

    def get_irrigation_history(self, limit=20):
        return list(self.events)[:limit]


class FakeRedis:
    """RedisClient tối thiểu: get/set JSON-ish + .redis cho list/hash."""

    def __init__(self):
        self.values = {}
        self.redis = MagicMock()
        self.redis.lrange.return_value = []
        self.redis.set.side_effect = self._raw_set
        self.redis.eval.side_effect = self._release_raw

    def _raw_set(self, key, value, nx=False, ex=None, px=None):
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def _release_raw(self, script, count, key, token):
        if self.values.get(key) == token:
            del self.values[key]
            return 1
        return 0

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value, expire=None):
        self.values[key] = value
        return True


class FakeActuator:
    def __init__(self, accept=True, state=None):
        self.accept = accept
        self.state = state
        self.calls = []

    def turn_actuator_on(self, feed_key='pump', *a, **k):
        self.calls.append(('on', feed_key))
        return self.accept

    def turn_actuator_off(self, feed_key='pump', *a, **k):
        self.calls.append(('off', feed_key))
        return self.accept

    def get_actuator_state(self, feed_key='pump', *a, **k):
        return self.state


def reset_singletons(test):
    for cls in (IrrigationScheduler, WaterPumpController, DataManager,
                IrrigationDecisionMaker, SystemConfigManager):
        cls._instance = None
        test.addCleanup(setattr, cls, '_instance', None)


class PortConformanceTest(unittest.TestCase):
    def test_bigdata_adapters_implement_ports(self):
        self.assertTrue(issubclass(BigDataAdafruitAdapter, SensorSource))
        self.assertTrue(issubclass(BigDataAdafruitAdapter, ActuatorGateway))
        self.assertTrue(issubclass(RedisDocumentStore, DocumentStore))
        self.assertTrue(issubclass(RedisLatestRepository, TimeSeriesRepository))

    def test_legacy_firebase_implements_document_store(self):
        self.assertTrue(issubclass(FirebaseClient, DocumentStore))

    @unittest.skipUnless(importlib.util.find_spec('Adafruit_IO') and importlib.util.find_spec('paho'),
                         'Adafruit_IO/paho chưa cài; legacy client chưa được kiểm tra ở môi trường này')
    def test_legacy_adafruit_client_implements_ports(self):
        from src.adapters.cloud.adafruit.client import AdafruitIOClient
        self.assertTrue(issubclass(AdafruitIOClient, SensorSource))
        self.assertTrue(issubclass(AdafruitIOClient, ActuatorGateway))


class RedisLatestRepositoryTest(unittest.TestCase):
    def repo(self, hashes):
        redis = MagicMock()
        redis.hgetall.side_effect = lambda key: hashes.get(key, {})
        return RedisLatestRepository(lambda: redis), redis

    def test_zone_key_and_greenhouse_scope_key(self):
        self.assertEqual(latest_key('gh02', 'z3', 'co2'), 'gh:gh02:z:z3:latest:co2')
        # water_level là scope nhà kính: zone bị bỏ qua, không có bản ghi giả theo zone
        self.assertEqual(latest_key('gh02', 'z3', 'water_level'), 'gh:gh02:water_level:latest')
        self.assertEqual(latest_key('gh02', None, 'water_level'), 'gh:gh02:water_level:latest')
        with self.assertRaises(ValueError):
            latest_key('gh02', None, 'co2')

    def test_get_latest_keeps_scope_and_missing_data(self):
        repo, _ = self.repo({
            'gh:gh01:water_level:latest': {
                b'event_time': b'2026-11-11T10:00:00Z', b'value': b'61.5', b'unit': b'%',
                b'status': b'normal', b'quality': b'valid', b'message_id': b'm1'},
        })
        point = repo.get_latest('gh01', 'z4', 'water_level')
        self.assertIsNone(point.zone_id)
        self.assertEqual(point.value, 61.5)
        self.assertEqual(point.event_time, datetime(2026, 11, 11, 10, tzinfo=timezone.utc))
        self.assertIsNone(repo.get_latest('gh01', 'z1', 'temperature'))  # thiếu → None, không phải 0

    def test_bad_or_naive_timestamp_is_not_a_reading(self):
        for bad in ('', 'not-a-time', '2026-11-11T10:00:00'):  # không timezone
            repo, _ = self.repo({'gh:gh01:z:z1:latest:temperature': {'event_time': bad, 'value': '20'}})
            self.assertIsNone(repo.get_latest('gh01', 'z1', 'temperature'), bad)

    def test_unparseable_value_is_none_not_zero(self):
        repo, _ = self.repo({'gh:gh01:z:z1:latest:temperature': {
            'event_time': '2026-11-11T10:00:00Z', 'value': 'NaN-ish', 'quality': 'valid'}})
        self.assertIsNone(repo.get_latest('gh01', 'z1', 'temperature').value)

    def test_query_readings_validates_before_reporting_unavailable(self):
        repo, redis = self.repo({})
        start = datetime(2026, 11, 11, tzinfo=timezone.utc)
        end = start + timedelta(hours=1)
        with self.assertRaisesRegex(ValueError, 'timezone'):
            repo.query_readings('gh01', 'z1', 'co2', datetime(2026, 11, 11), end)
        with self.assertRaisesRegex(ValueError, 'sau start'):
            repo.query_readings('gh01', 'z1', 'co2', end, start)
        for limit in (0, 2001):
            with self.assertRaisesRegex(ValueError, 'limit'):
                repo.query_readings('gh01', 'z1', 'co2', start, end, limit=limit)
        with self.assertRaises(DependencyUnavailable):  # hợp lệ nhưng chưa có Cassandra: lỗi rõ, không rỗng
            repo.query_readings('gh01', 'z1', 'co2', start, end)
        redis.hgetall.assert_not_called()


class BigDataAdapterTest(unittest.TestCase):
    def adapter(self, hashes, **kw):
        redis = MagicMock()
        redis.hgetall.side_effect = lambda key: hashes.get(key, {})
        return BigDataAdafruitAdapter(repository=RedisLatestRepository(lambda: redis), **kw), redis

    def test_get_last_data_has_legacy_dict_shape_for_collectors(self):
        adapter, _ = self.adapter({'gh:gh01:z:z1:latest:temperature': {
            'event_time': '2026-11-11T10:00:00Z', 'value': '23.5', 'quality': 'valid', 'message_id': 'm9'}})
        data = adapter.get_last_data('temperature-feed')
        self.assertEqual((data['id'], data['value'], data['created_at']),
                         ('m9', '23.5', '2026-11-11T10:00:00+00:00'))

    def test_feed_names_map_to_specific_sensor(self):
        self.assertEqual(BigDataAdafruitAdapter._feed_to_sensor_type('greenhouse-soil_temperature'), 'soil_temperature')
        self.assertEqual(BigDataAdafruitAdapter._feed_to_sensor_type('soil-moisture'), 'soil_moisture')
        self.assertEqual(BigDataAdafruitAdapter._feed_to_sensor_type('co2'), 'co2')

    def test_zone_is_configurable_not_hardcoded(self):
        adapter, redis = self.adapter({}, greenhouse_id='gh03', zone_id='z2')
        adapter.get_last_data('humidity')
        redis.hgetall.assert_called_with('gh:gh03:z:z2:latest:humidity')
        adapter.get_actuator_state()
        redis.hgetall.assert_called_with('gh:gh03:z:z2:actuator:pump:state')

    def test_pump_state_is_device_confirmed_only(self):
        key = 'gh:gh01:z:z1:actuator:pump:state'
        for observed, expected in (('on', True), ('off', False), ('rejected', None), (None, None)):
            adapter, _ = self.adapter({key: {'state': observed} if observed else {}})
            self.assertEqual(adapter.get_actuator_state(), expected, observed)

    def test_check_connection_follows_redis(self):
        redis = MagicMock()
        adapter = BigDataAdafruitAdapter(repository=RedisLatestRepository(lambda: redis))
        redis.ping.return_value = True
        self.assertTrue(adapter.check_connection())
        redis.ping.side_effect = ConnectionError
        self.assertFalse(adapter.check_connection())


class InjectionTest(unittest.TestCase):
    def setUp(self):
        reset_singletons(self)

    def test_scheduler_persists_through_injected_document_store(self):
        store = MemoryDocumentStore()
        redis = FakeRedis()
        scheduler = IrrigationScheduler(document_store=store, redis_client=redis,
                                        pump_controller=MagicMock(), config=FakeConfig())
        result = scheduler.add_schedule({'name': 'morning', 'days': ['monday'], 'start_time': '06:30', 'duration': 120})
        self.assertTrue(result['success'])
        saved = store.data['schedules']
        self.assertEqual(list(saved.values())[0]['name'], 'morning')
        self.assertNotIn('id', list(saved.values())[0])  # id là key, không lặp trong giá trị

    def test_scheduler_loads_from_document_store_when_cache_empty(self):
        store = MemoryDocumentStore()
        store.set('schedules', {'s1': {'name': 'evening', 'days': ['friday'], 'start_time': '18:00', 'duration': 60}})
        scheduler = IrrigationScheduler(document_store=store, redis_client=FakeRedis(),
                                        pump_controller=MagicMock(), config=FakeConfig())
        self.assertEqual([s['id'] for s in scheduler.get_schedules()], ['s1'])

    def test_scheduler_workers_share_a_per_minute_claim(self):
        store, redis = MemoryDocumentStore(), FakeRedis()
        now = datetime.now()
        schedule = {'name': 'shared', 'days': [now.strftime('%A').lower()],
                    'start_time': now.strftime('%H:%M'), 'duration': 60}
        workers = []
        pump = MagicMock()
        pump.get_status.return_value = {'is_on': False}
        pump.turn_on.return_value = {'success': True, 'message': 'accepted'}
        for _ in range(2):
            IrrigationScheduler._instance = None
            worker = IrrigationScheduler(document_store=store, redis_client=redis,
                                         pump_controller=pump, config=FakeConfig())
            workers.append(worker)
        workers[0].add_schedule(schedule)
        for worker in workers:
            worker.load_schedules()

        first = workers[0].check_schedules()
        second = workers[1].check_schedules()
        repeated = workers[0].check_schedules()
        self.assertEqual(len(first['actions_taken']), 1)
        self.assertEqual(second['actions_taken'][0]['skipped'], 'already_claimed')
        self.assertEqual(repeated['actions_taken'][0]['skipped'], 'already_claimed')
        pump.turn_on.assert_called_once()

    def test_scheduler_fails_closed_when_redis_lock_is_unavailable(self):
        redis = FakeRedis()
        redis.redis.set.side_effect = ConnectionError('offline')
        pump = MagicMock()
        scheduler = IrrigationScheduler(document_store=MemoryDocumentStore(), redis_client=redis,
                                        pump_controller=pump, config=FakeConfig())
        result = scheduler.check_schedules()
        self.assertEqual(result['skipped'], 'lock_unavailable')
        pump.check_scheduled_actions.assert_not_called()
        pump.turn_on.assert_not_called()

    def test_pump_command_rejected_by_gateway_does_not_mark_pump_on(self):
        actuator = FakeActuator(accept=False)
        pump = WaterPumpController(actuator=actuator, document_store=MemoryDocumentStore(),
                                   redis_client=FakeRedis(), config=FakeConfig())
        result = pump.turn_on(duration=30)
        self.assertFalse(result['success'])
        self.assertFalse(pump.get_status()['is_on'])
        self.assertEqual(actuator.calls, [('on', 'pump-feed')])

    def test_pump_cycle_records_event_in_injected_store(self):
        store = MemoryDocumentStore()
        actuator = FakeActuator(accept=True)
        pump = WaterPumpController(actuator=actuator, document_store=store,
                                   redis_client=FakeRedis(), config=FakeConfig())
        self.assertTrue(pump.turn_on(duration=30)['success'])
        actuator.state = True
        self.assertTrue(pump.turn_off()['success'])
        self.assertEqual(len(store.events), 1)
        self.assertEqual(store.events[0]['source'], 'manual')

    def _collector(self, raw):
        source = MagicMock()
        source.get_last_data.return_value = raw
        store, redis = MemoryDocumentStore(), FakeRedis()
        collector = TemperatureCollector(sensor_source=source, document_store=store,
                                         redis_client=redis, config=FakeConfig())
        return collector, source, store, redis

    def test_collector_reads_from_injected_source_and_stores(self):
        collector, source, store, redis = self._collector(
            {'id': 'm1', 'value': '27.5', 'created_at': datetime.now(timezone.utc).isoformat()})
        reading = collector.collect_latest_data(force_refresh=True)
        self.assertEqual(reading.value, 27.5)
        source.get_last_data.assert_called_once_with('temperature-feed')
        self.assertEqual(store.sensor_rows[0][0], 'temperature')
        self.assertIn('sensor:temperature:latest', redis.values)

    def test_collector_does_not_cache_fabricated_zero_on_bad_payload(self):
        # Object không có .get làm process_raw_data lỗi → collector từng cache reading 0.0 "mới".
        collector, _, store, redis = self._collector(object())
        self.assertIsNone(collector.collect_latest_data(force_refresh=True))
        self.assertEqual(redis.values, {})
        self.assertEqual(store.sensor_rows, [])

    def test_data_manager_accepts_injected_collectors(self):
        collector, *_ = self._collector(None)
        manager = DataManager(collectors={SensorType.TEMPERATURE: collector},
                              redis_client=FakeRedis(), config=FakeConfig())
        self.assertEqual(list(manager.collectors), [SensorType.TEMPERATURE])
        self.assertEqual(list(manager.last_collection_time), [SensorType.TEMPERATURE])

    def test_decision_maker_accepts_all_business_dependencies(self):
        data_manager = MagicMock()
        analyzer = MagicMock()
        pump = MagicMock()
        store = MemoryDocumentStore()
        redis = FakeRedis()
        decision_maker = IrrigationDecisionMaker(
            data_manager=data_manager, environment_analyzer=analyzer,
            pump_controller=pump, document_store=store, redis_client=redis,
            config=FakeConfig())
        self.assertIs(decision_maker.data_manager, data_manager)
        self.assertIs(decision_maker.environment_analyzer, analyzer)
        self.assertIs(decision_maker.pump_controller, pump)
        self.assertIs(decision_maker.document_store, store)
        self.assertIs(decision_maker.redis_client, redis)

    def test_system_config_accepts_injected_stores_and_saves_utc(self):
        store = MemoryDocumentStore()
        redis = FakeRedis()
        manager = SystemConfigManager(document_store=store, redis_client=redis,
                                      config_loader=FakeConfig())
        self.assertIs(manager.document_store, store)
        self.assertIs(manager.redis_client, redis)
        self.assertTrue(manager.save_config())
        updated = datetime.fromisoformat(store.data['config']['_last_updated'])
        self.assertEqual(updated.utcoffset(), timedelta(0))

    def test_models_normalize_legacy_naive_timestamps_to_utc(self):
        reading = TemperatureReading(value=25, timestamp='2026-11-11T10:00:00')
        snapshot = EnvironmentSnapshot(timestamp=datetime(2026, 11, 11, 10))
        self.assertEqual(reading.timestamp,
                         datetime(2026, 11, 11, 10, tzinfo=timezone.utc))
        self.assertEqual(snapshot.timestamp,
                         datetime(2026, 11, 11, 10, tzinfo=timezone.utc))
        self.assertEqual(EnvironmentSnapshot().timestamp.utcoffset(), timedelta(0))

    def test_optimized_data_manager_uses_the_single_data_manager(self):
        self.assertIs(OptimizedDataManager, DataManager)

    def test_bigdata_snapshot_cache_lives_3_seconds_not_minutes(self):
        """F09: ở Big Data snapshot chỉ cache 3 s (legacy 120 s); cache cũ hơn phải lấy lại từ collector."""
        class BigDataConfig(FakeConfig):
            def get(self, key, default=None):
                return 'bigdata' if key == 'data_source' else default

        class ExpiringRedis(FakeRedis):
            def __init__(self):
                super().__init__()
                self.expires = []

            def set(self, key, value, expire=None):
                self.expires.append(expire)
                return super().set(key, value, expire)

        now = datetime.now(timezone.utc)
        collector = MagicMock(stale_threshold=60)
        collector.get_latest_reading_from_cache.return_value = TemperatureReading(value=31.0, raw_value='31.0',
                                                                                  timestamp=now)
        redis = ExpiringRedis()
        manager = DataManager(collectors={SensorType.TEMPERATURE: collector}, redis_client=redis,
                              config=BigDataConfig())

        def cache_snapshot(age_s):  # ghi bằng chính hàm của core, reading có raw_value như collector tạo
            at = now - timedelta(seconds=age_s)
            manager._cache_snapshot(EnvironmentSnapshot(
                timestamp=at, temperature=TemperatureReading(value=20.0, raw_value='20.0', timestamp=at)))

        cache_snapshot(2)
        self.assertEqual(manager.get_environment_snapshot().temperature.value, 20.0)  # còn trong 3 s: dùng cache
        collector.get_latest_reading_from_cache.assert_not_called()
        cache_snapshot(4)
        self.assertEqual(manager.get_environment_snapshot().temperature.value, 31.0)  # quá 3 s: lấy lại
        self.assertEqual(redis.expires, [3, 3, 3])  # mọi lần ghi cache đều hết hạn sau 3 s

    def test_catalog_reading_uses_unit_scope_and_non_overlapping_status(self):
        water = CatalogSensorReading(sensor_type=SensorType.WATER_LEVEL, value=10)
        co2 = CatalogSensorReading(sensor_type=SensorType.CO2, value=2600)
        flow = CatalogSensorReading(sensor_type=SensorType.WATER_FLOW, value=0)
        self.assertEqual((water.unit, water.scope, water.status),
                         ('%', 'greenhouse', SensorStatus.CRITICAL))
        self.assertEqual(co2.status, SensorStatus.CRITICAL)
        self.assertEqual(flow.status, SensorStatus.UNKNOWN)

    def test_catalog_collector_preserves_greenhouse_scope(self):
        source = MagicMock()
        source.get_last_data.return_value = {
            'id': 'water-1', 'value': '61.5', 'quality': 'valid',
            'created_at': datetime.now(timezone.utc).isoformat(), 'source': 'simulator',
        }
        store = MemoryDocumentStore()
        collector = CatalogCollector(SensorType.WATER_LEVEL, sensor_source=source,
                                     document_store=store, redis_client=FakeRedis(),
                                     config=FakeConfig())
        reading = collector.collect_latest_data(force_refresh=True)
        self.assertEqual(reading.scope, 'greenhouse')
        self.assertEqual(reading.metadata['source'], 'simulator')
        source.get_last_data.assert_called_once_with('water_level')
        self.assertEqual(store.sensor_rows[0][0], 'water_level')

    def test_catalog_collector_rejects_non_finite_values(self):
        for value in ('not-a-number', 'NaN', 'Infinity', None):
            source = MagicMock()
            source.get_last_data.return_value = {
                'value': value, 'created_at': datetime.now(timezone.utc).isoformat(),
            }
            store = MemoryDocumentStore()
            redis = FakeRedis()
            collector = CatalogCollector(SensorType.CO2, sensor_source=source,
                                         document_store=store, redis_client=redis,
                                         config=FakeConfig())
            self.assertIsNone(collector.collect_latest_data(force_refresh=True), value)
            self.assertEqual(store.sensor_rows, [], value)
            self.assertEqual(redis.values, {}, value)

    def test_data_manager_uses_ten_bigdata_slots_and_four_legacy_feeds(self):
        factory = MagicMock()
        factory.get_config_loader.return_value = FakeConfig()
        factory.create_sensor_source.return_value = MagicMock()
        factory.create_redis_client.return_value = FakeRedis()
        factory.create_document_store.return_value = MemoryDocumentStore()
        with patch('src.infrastructure.get_service_factory', return_value=factory), \
             patch.dict('os.environ', {'DATA_SOURCE': 'bigdata'}):
            manager = DataManager(redis_client=FakeRedis(), config=FakeConfig())
        self.assertEqual(set(manager.collectors), set(SensorType))
        self.assertEqual(len(manager.get_environment_snapshot(collect_if_needed=False).dict()), 11)

        DataManager._instance = None
        with patch('src.infrastructure.get_service_factory', return_value=factory), \
             patch.dict('os.environ', {'DATA_SOURCE': 'adafruit'}):
            manager = DataManager(redis_client=FakeRedis(), config=FakeConfig())
        self.assertEqual(len(manager.collectors), 4)
        snapshot = manager.get_environment_snapshot(collect_if_needed=False)
        self.assertIsNone(snapshot.water_level)
        self.assertIsNone(snapshot.co2)


if __name__ == '__main__':
    unittest.main()
