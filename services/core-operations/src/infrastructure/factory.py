"""
Factory để khởi tạo các thành phần chính của ứng dụng.
"""
import logging
import os
import threading
import time
from typing import Any, Dict
from .config.config_loader import ConfigLoader
from .database import RedisClient, FirebaseClient
from .database.redis_document_store import RedisDocumentStore
from config.sensor_catalog import SENSOR_CATALOG
from src.adapters.bigdata.actuator_feedback import ActuatorFeedback, FeedbackRunner
from src.adapters.bigdata.cassandra_daily_stats import CassandraDailyStatsRepository
from src.adapters.bigdata.cassandra_history import CassandraAggregatesRepository, CassandraAlertsRepository
from src.adapters.bigdata.cassandra_readings import CassandraReadingsRepository
from src.adapters.bigdata.pump_commands import PumpCommandService, producer_config
from src.adapters.bigdata.redis_latest_repository import RedisLatestRepository
from src.adapters.cloud.adafruit.bigdata_adapter import BigDataAdafruitAdapter
from src.core.ports import (
    ActuatorGateway,
    DependencyUnavailable,
    DocumentStore,
    SensorSource,
    TimeSeriesRepository,
)
from .database.connections import get_redis_client, get_firebase_db_reference

logger = logging.getLogger(__name__)


def _all_cassandra_hosts_down(session) -> bool:
    """Driver đã đánh dấu mọi host nó biết là down. Session giả (test) hay metadata chưa có: coi là còn dùng được."""
    try:
        hosts = list(session.cluster.metadata.all_hosts())
    except Exception:  # noqa: BLE001
        return False
    return bool(hosts) and all(getattr(h, "is_up", None) is False for h in hosts)


class ServiceFactory:
    """
    Factory để khởi tạo và quản lý các service dependencies.
    """
    
    _instance = None
    
    def __new__(cls):
        """Singleton pattern."""
        if cls._instance is None:
            cls._instance = super(ServiceFactory, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self):
        """Khởi tạo factory nếu chưa được khởi tạo."""
        if self._initialized:
            return
            
        logger.info("Initializing ServiceFactory")
        self.config_loader = ConfigLoader()
        self.services = {}
        self._cassandra_lock = threading.Lock()
        self._cassandra_retry_at = 0.0  # time.monotonic(): trước mốc này không thử kết nối lại Cassandra
        self._initialized = True
        
    def get_config_loader(self) -> ConfigLoader:
        """
        Lấy instance của ConfigLoader.
        
        Returns:
            ConfigLoader instance
        """
        return self.config_loader
        
    def create_redis_client(self) -> RedisClient:
        """
        Tạo và trả về RedisClient.
        
        Returns:
            RedisClient instance
        """
        if 'redis_client' not in self.services:
            # Sử dụng hàm get_redis_client từ connections.py thay vì tạo mới
            self.services['redis_client'] = get_redis_client()
            logger.info("Created Redis client")
        return self.services['redis_client']
        
    @property
    def data_source(self) -> str:
        """``adafruit`` (legacy, mặc định) hoặc ``bigdata``; đọc env mỗi lần để test đổi được."""
        return os.getenv("DATA_SOURCE", "adafruit").lower()

    def override(self, name: str, instance) -> None:
        """Inject dependency thay cho cài đặt mặc định (dùng trong test hoặc composition root).

        ``name``: ``redis_client`` | ``device_client`` | ``time_series_repository`` |
        ``document_store:<base_path>``.
        """
        self.services[name] = instance

    # --- Ports -----------------------------------------------------------------

    def create_document_store(self, base_path: str = "") -> DocumentStore:
        """DocumentStore: RedisDocumentStore (bigdata) hoặc FirebaseClient (legacy, cần credentials)."""
        base_path = base_path or ""
        service_key = f"document_store:{base_path}"
        if service_key not in self.services:
            if self.data_source == "bigdata":
                self.services[service_key] = RedisDocumentStore(base_path)
                logger.info(f"Using RedisDocumentStore for '{base_path}' (DATA_SOURCE=bigdata)")
            else:
                # Legacy thiếu cấu hình phải báo lỗi, không âm thầm đổi kho dữ liệu.
                _ = get_firebase_db_reference("")
                self.services[service_key] = FirebaseClient(base_path)
                logger.info(f"Created Firebase client with base path: '{base_path}'")
        return self.services[service_key]

    def _device_client(self):
        """Một client phục vụ cả SensorSource lẫn ActuatorGateway."""
        if 'device_client' not in self.services:
            if self.data_source == "bigdata":
                self.services['device_client'] = BigDataAdafruitAdapter()
                logger.info("Using BigDataAdafruitAdapter (DATA_SOURCE=bigdata)")
            else:
                from src.adapters.cloud.adafruit import AdafruitIOClient
                credentials = self.config_loader.get_adafruit_credentials()
                self.services['device_client'] = AdafruitIOClient(
                    username=credentials['username'],
                    key=credentials['key']
                )
                logger.info("Created Adafruit IO client")
        return self.services['device_client']

    def create_sensor_source(self) -> SensorSource:
        return self._device_client()

    def create_actuator_gateway(self) -> ActuatorGateway:
        return self._device_client()

    # --- Điều khiển bơm qua pipeline (ADR-0002) -------------------------------------------

    @property
    def kafka_bootstrap(self) -> str:
        return os.getenv("KAFKA_BOOTSTRAP_SERVERS", "")

    def _require_pipeline(self) -> None:
        if self.data_source != "bigdata" or not self.kafka_bootstrap:
            raise DependencyUnavailable("Điều khiển bơm qua pipeline cần DATA_SOURCE=bigdata và KAFKA_BOOTSTRAP_SERVERS")

    def create_pump_command_service(self) -> PumpCommandService:
        if 'pump_command_service' not in self.services:
            self._require_pipeline()
            from confluent_kafka import Producer  # import muộn: legacy/test không cần thư viện này

            timeout = float(os.getenv("PUMP_COMMAND_DELIVERY_TIMEOUT_S", "5"))
            self.services['pump_command_service'] = PumpCommandService(
                self.create_redis_client().redis,
                Producer(producer_config(self.kafka_bootstrap, timeout)),
                topic=os.getenv("KAFKA_COMMAND_TOPIC", "iot.actuator.commands"),
                expires_s=int(os.getenv("PUMP_COMMAND_EXPIRES_S", "60")),
                delivery_timeout_s=timeout,
                manual_hold_s=int(os.getenv("PUMP_MANUAL_HOLD_S", "900")),
            )
        return self.services['pump_command_service']

    def command_status_reader(self) -> PumpCommandService:
        """Đọc `cmd:{id}` chỉ cần Redis, không cần Kafka."""
        return PumpCommandService(self.create_redis_client().redis, producer=None)

    def start_actuator_feedback(self) -> bool:
        """Luồng nền đọc iot.actuator.{state,results} → Redis. Không có Kafka thì bỏ qua (không lỗi)."""
        if 'actuator_feedback' in self.services:
            return True
        try:
            self._require_pipeline()
        except DependencyUnavailable as exc:
            logger.info("Không chạy actuator feedback: %s", exc)
            return False
        from confluent_kafka import Consumer

        conf = {
            "bootstrap.servers": self.kafka_bootstrap,
            "group.id": os.getenv("ACTUATOR_FEEDBACK_GROUP", "core-actuator-feedback"),
            "client.id": "core-operations-feedback",
            "enable.auto.commit": False,
            # state là topic compacted: group mới đọc từ đầu để dựng lại trạng thái mới nhất mỗi zone.
            "auto.offset.reset": "earliest",
            "logger": logging.getLogger("librdkafka.feedback"),
        }
        topics = [os.getenv("KAFKA_STATE_TOPIC", "iot.actuator.state"),
                  os.getenv("KAFKA_RESULT_TOPIC", "iot.actuator.results")]
        runner = FeedbackRunner(ActuatorFeedback(self.create_redis_client().redis), lambda: Consumer(conf), topics)
        runner.start()
        self.services['actuator_feedback'] = runner
        return True

    def stop_actuator_feedback(self) -> None:
        runner = self.services.pop('actuator_feedback', None)
        if runner is not None:
            runner.stop()
            runner.join(timeout=5)

    def create_cassandra_session(self):
        """Session Cassandra cho đọc lịch sử. Lỗi kết nối không được cache: request sau thử lại.

        Cassandra dừng rồi chạy lại (IP container có thể đổi): driver đánh dấu mọi host down và chỉ thử lại theo
        reconnection policy, với IP cũ. Khi mọi host đều down, bỏ session cũ và kết nối lại từ tên host (resolve DNS
        lại). Sau một lần kết nối lỗi, không thử lại trong `CASSANDRA_RETRY_COOLDOWN_S` để các request dồn tới lúc
        Cassandra tắt trả 503 ngay thay vì cùng chờ connect timeout.
        """
        with self._cassandra_lock:
            session = self.services.get('cassandra_session')
            if session is not None:
                if not _all_cassandra_hosts_down(session):
                    return session
                logger.warning("Mọi host Cassandra đều down: bỏ session cũ, kết nối lại")
                self.services.pop('cassandra_session', None)
                try:
                    session.cluster.shutdown()
                except Exception:  # noqa: BLE001
                    pass
            host = os.getenv("CASSANDRA_HOST", "")
            if self.data_source != "bigdata" or not host:
                raise DependencyUnavailable("Lịch sử cần DATA_SOURCE=bigdata và CASSANDRA_HOST")
            now = time.monotonic()
            if now < self._cassandra_retry_at:
                raise DependencyUnavailable(f"Cassandra {host} chưa kết nối lại được, thử lại sau")
            from cassandra.cluster import Cluster  # import muộn: legacy/test không cần driver này
            from cassandra.policies import ConstantReconnectionPolicy, RoundRobinPolicy
            from cassandra.query import dict_factory

            cluster = None
            try:
                # Mặc định của driver là exponential tới 600 s: Cassandra tắt 2 phút thì lần thử kế tiếp có thể cách
                # thêm vài phút. Thử đều đặn để host lên lại sớm.
                cluster = Cluster([host], port=int(os.getenv("CASSANDRA_PORT", "9042")), connect_timeout=5,
                                  control_connection_timeout=5, load_balancing_policy=RoundRobinPolicy(),
                                  reconnection_policy=ConstantReconnectionPolicy(
                                      delay=float(os.getenv("CASSANDRA_RECONNECT_DELAY_S", "2")), max_attempts=None))
                session = cluster.connect()
            except Exception as exc:  # noqa: BLE001 - NoHostAvailable, DNS...
                self._cassandra_retry_at = now + float(os.getenv("CASSANDRA_RETRY_COOLDOWN_S", "5"))
                if cluster is not None:
                    try:
                        cluster.shutdown()
                    except Exception:  # noqa: BLE001
                        pass
                raise DependencyUnavailable(f"Không kết nối được Cassandra {host}: {exc}") from exc
            session.row_factory = dict_factory
            session.default_timeout = 10
            self.services['cassandra_session'] = session
            self._cassandra_retry_at = 0.0
            logger.info("Đã kết nối Cassandra %s", host)
            return session

    @staticmethod
    def _greenhouse_scope_sensors():
        return [s['sensor_type'] for s in SENSOR_CATALOG['sensors'] if s['scope'] == 'greenhouse']

    def create_aggregates_repository(self) -> CassandraAggregatesRepository:
        """Aggregate 1 phút (Spark Q3). Session Cassandra tạo lúc truy vấn đầu tiên."""
        if 'aggregates_repository' not in self.services:
            self.services['aggregates_repository'] = CassandraAggregatesRepository(
                self.create_cassandra_session, self._greenhouse_scope_sensors(),
                greenhouse_scope_key=SENSOR_CATALOG['topology']['greenhouse_scope_key'],
                keyspace=os.getenv("CASSANDRA_KEYSPACE", "iot"))
        return self.services['aggregates_repository']

    def create_alerts_repository(self) -> CassandraAlertsRepository:
        """Cảnh báo (Spark Q4). Session Cassandra tạo lúc truy vấn đầu tiên."""
        if 'alerts_repository' not in self.services:
            self.services['alerts_repository'] = CassandraAlertsRepository(
                self.create_cassandra_session,
                greenhouse_scope_key=SENSOR_CATALOG['topology']['greenhouse_scope_key'],
                keyspace=os.getenv("CASSANDRA_KEYSPACE", "iot"))
        return self.services['alerts_repository']

    def create_daily_stats_repository(self) -> CassandraDailyStatsRepository:
        """Thống kê ngày (batch B1). Session Cassandra tạo lúc truy vấn đầu tiên."""
        if 'daily_stats_repository' not in self.services:
            self.services['daily_stats_repository'] = CassandraDailyStatsRepository(
                self.create_cassandra_session, self._greenhouse_scope_sensors(),
                greenhouse_scope_key=SENSOR_CATALOG['topology']['greenhouse_scope_key'],
                keyspace=os.getenv("CASSANDRA_KEYSPACE", "iot"))
        return self.services['daily_stats_repository']

    def create_time_series_repository(self) -> TimeSeriesRepository:
        if 'time_series_repository' not in self.services:
            if self.data_source != "bigdata":
                raise DependencyUnavailable("TimeSeriesRepository chỉ có ở DATA_SOURCE=bigdata")
            readings = CassandraReadingsRepository(
                self.create_cassandra_session,
                greenhouse_scope_sensors=[s['sensor_type'] for s in SENSOR_CATALOG['sensors']
                                          if s['scope'] == 'greenhouse'],
                greenhouse_scope_key=SENSOR_CATALOG['topology']['greenhouse_scope_key'],
                keyspace=os.getenv("CASSANDRA_KEYSPACE", "iot"),
            )
            self.services['time_series_repository'] = RedisLatestRepository(
                lambda: self.create_redis_client().redis, readings=readings)
        return self.services['time_series_repository']

    # --- Tên cũ (deprecated): giữ cho caller chưa chuyển sang ports ----------------

    def create_firebase_client(self, base_path: str = "") -> DocumentStore:
        return self.create_document_store(base_path)

    def create_adafruit_client(self):
        return self._device_client()

    def initialize_data_plane(self) -> None:
        """Chuẩn bị nguồn dữ liệu khi khởi động. Cài đặt tự quyết định làm gì (legacy tạo feed,
        Big Data bỏ qua) nên lifecycle không rẽ nhánh theo mode."""
        config = self.get_config_loader()
        feed_keys = [
            config.get('adafruit.sensor_feeds.light'),
            config.get('adafruit.sensor_feeds.temperature'),
            config.get('adafruit.sensor_feeds.humidity'),
            config.get('adafruit.sensor_feeds.soil_moisture'),
            config.get('adafruit.actuator_feeds.water_pump'),
        ]
        self.create_sensor_source().initialize_feeds([key for key in feed_keys if key])

    def check_dependencies(self) -> Dict[str, Any]:
        """Readiness theo mode. Big Data chỉ yêu cầu Redis và không chạm Adafruit;
        legacy yêu cầu thêm Adafruit. Không đổi lỗi thành dữ liệu giả."""
        connections: Dict[str, str] = {}
        try:
            connections["redis"] = "ok" if self.create_redis_client().redis.ping() else "error"
        except Exception:
            connections["redis"] = "error"

        required = ["redis"]
        if self.data_source == "bigdata":
            connections["adafruit"] = "skipped"
        else:
            required.append("adafruit")
            try:
                connections["adafruit"] = "ok" if self.create_sensor_source().check_connection() else "error"
            except Exception:
                connections["adafruit"] = "error"
        return {
            "data_source": self.data_source,
            "connections": connections,
            "required": required,
            "ready": all(connections[name] == "ok" for name in required),
        }

    def init_all_services(self) -> None:
        """Khởi tạo tất cả các service."""
        # Không gọi init_database_connections() ở đây nữa vì nó đã được gọi trong lifespan
        self.create_redis_client()
        self.create_document_store()
        self.create_sensor_source()
        logger.info("All services initialized")
