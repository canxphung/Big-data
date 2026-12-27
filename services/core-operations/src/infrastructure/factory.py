"""
Factory để khởi tạo các thành phần chính của ứng dụng.
"""
import logging
import os
import threading
import time
from typing import Any, Dict
from .config.config_loader import ConfigLoader
from .database import RedisClient
from .database.redis_document_store import RedisDocumentStore
from config.sensor_catalog import SENSOR_CATALOG
from src.adapters.bigdata.actuator_feedback import ActuatorFeedback, FeedbackRunner
from src.adapters.bigdata.cassandra_daily_stats import CassandraDailyStatsRepository
from src.adapters.bigdata.cassandra_history import CassandraAggregatesRepository, CassandraAlertsRepository
from src.adapters.bigdata.cassandra_readings import CassandraReadingsRepository
from src.adapters.bigdata.cassandra_security import cluster_security_options, describe as describe_security
from src.adapters.bigdata.kafka_security import client_security_options
from src.adapters.bigdata.pump_commands import PumpCommandService, producer_config
from src.adapters.bigdata.redis_latest_repository import RedisLatestRepository
from src.adapters.bigdata.device_adapter import BigDataDeviceAdapter
from src.core.ports import (
    ActuatorGateway,
    DependencyUnavailable,
    DocumentStore,
    SensorSource,
    TimeSeriesRepository,
)
from .database.connections import get_redis_client

logger = logging.getLogger(__name__)

OLD_SENSOR_DATA_KEY = "core:document_store:v1:old_sensor_data"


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
        
    def override(self, name: str, instance) -> None:
        """Inject dependency thay cho cài đặt mặc định (dùng trong test hoặc composition root).

        ``name``: ``redis_client`` | ``device_client`` | ``time_series_repository`` |
        ``document_store:<base_path>``.
        """
        self.services[name] = instance

    # --- Ports -----------------------------------------------------------------

    def create_document_store(self, base_path: str = "") -> DocumentStore:
        """DocumentStore trên Redis (config, lịch tưới, lịch sử sự kiện)."""
        base_path = base_path or ""
        service_key = f"document_store:{base_path}"
        if service_key not in self.services:
            self.services[service_key] = RedisDocumentStore(base_path)
            logger.info(f"Using RedisDocumentStore for '{base_path}'")
        return self.services[service_key]

    def create_greenhouse_registry(self):
        """Kho đăng ký nhà kính/khu vực trên RedisDocumentStore (dùng chung redis_client của factory)."""
        from src.adapters.bigdata.greenhouse_registry import GreenhouseRegistry
        return GreenhouseRegistry(redis_client=self.create_redis_client())

    def _device_client(self):
        """Một client phục vụ cả SensorSource lẫn ActuatorGateway."""
        if 'device_client' not in self.services:
            self.services['device_client'] = BigDataDeviceAdapter()
            logger.info("Using BigDataDeviceAdapter")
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
        if not self.kafka_bootstrap:
            raise DependencyUnavailable("Điều khiển bơm qua pipeline cần KAFKA_BOOTSTRAP_SERVERS")

    @staticmethod
    def _kafka_security() -> Dict[str, Any]:
        try:
            return client_security_options()
        except ValueError as exc:  # cấu hình sai: không kết nối, kể cả bằng plaintext
            logger.error("Cấu hình Kafka sai: %s", exc)
            raise DependencyUnavailable(f"Cấu hình Kafka sai: {exc}") from exc

    def create_pump_command_service(self) -> PumpCommandService:
        if 'pump_command_service' not in self.services:
            self._require_pipeline()
            from confluent_kafka import Producer  # import muộn: test không cần thư viện này

            timeout = float(os.getenv("PUMP_COMMAND_DELIVERY_TIMEOUT_S", "5"))
            self.services['pump_command_service'] = PumpCommandService(
                self.create_redis_client().redis,
                Producer({**producer_config(self.kafka_bootstrap, timeout), **self._kafka_security()}),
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
            security = self._kafka_security()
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
            **security,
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

    def get_telegram_runtime(self):
        """Runtime Telegram hai chiều (tùy chọn). Có thể inject qua `override('telegram_runtime', ...)`."""
        if 'telegram_runtime' not in self.services:
            from .telegram_runtime import TelegramRuntime
            self.services['telegram_runtime'] = TelegramRuntime(self)
        return self.services['telegram_runtime']

    def start_telegram_runtime(self) -> Dict[str, bool]:
        """Khởi động runner Telegram nếu đủ cấu hình và đang bật; lỗi không ảnh hưởng core."""
        try:
            return self.get_telegram_runtime().start()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không khởi động được Telegram runtime: %s", type(exc).__name__)
            return {"bot": False, "alerts": False}

    def sync_telegram_runtime(self) -> Dict[str, bool]:
        """Đồng bộ runner Telegram theo cấu hình mới nhất (bật/tắt không tạo luồng trùng)."""
        try:
            return self.get_telegram_runtime().sync()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không đồng bộ được Telegram runtime: %s", type(exc).__name__)
            return {"bot": False, "alerts": False}

    def stop_telegram_runtime(self) -> None:
        runtime = self.services.get('telegram_runtime')
        if runtime is not None:
            runtime.stop()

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
            if not host:
                raise DependencyUnavailable("Lịch sử cần CASSANDRA_HOST")
            now = time.monotonic()
            if now < self._cassandra_retry_at:
                raise DependencyUnavailable(f"Cassandra {host} chưa kết nối lại được, thử lại sau")
            from cassandra.cluster import Cluster  # import muộn: test không cần driver này
            from cassandra.policies import ConstantReconnectionPolicy, RoundRobinPolicy
            from cassandra.query import dict_factory

            try:
                security = cluster_security_options()
            except (ValueError, OSError) as exc:  # cấu hình sai: không kết nối, kể cả bằng plaintext
                self._cassandra_retry_at = now + float(os.getenv("CASSANDRA_RETRY_COOLDOWN_S", "5"))
                logger.error("Cấu hình Cassandra sai: %s", exc)
                raise DependencyUnavailable(f"Cấu hình Cassandra sai: {exc}") from exc
            cluster = None
            try:
                # Mặc định của driver là exponential tới 600 s: Cassandra tắt 2 phút thì lần thử kế tiếp có thể cách
                # thêm vài phút. Thử đều đặn để host lên lại sớm.
                cluster = Cluster([host], port=int(os.getenv("CASSANDRA_PORT", "9042")), connect_timeout=5,
                                  control_connection_timeout=5, load_balancing_policy=RoundRobinPolicy(),
                                  reconnection_policy=ConstantReconnectionPolicy(
                                      delay=float(os.getenv("CASSANDRA_RECONNECT_DELAY_S", "2")), max_attempts=None),
                                  **security)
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
            logger.info("Đã kết nối Cassandra %s (%s)", host, describe_security(security))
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

    def check_dependencies(self) -> Dict[str, Any]:
        """Readiness: chỉ Redis là bắt buộc (Kafka/Cassandra vắng thì API tương ứng trả 503).
        Không đổi lỗi thành dữ liệu giả."""
        connections: Dict[str, str] = {}
        try:
            connections["redis"] = "ok" if self.create_redis_client().redis.ping() else "error"
        except Exception:
            connections["redis"] = "error"

        required = ["redis"]
        return {
            "data_source": "bigdata",
            "connections": connections,
            "required": required,
            "ready": all(connections[name] == "ok" for name in required),
        }

    def _move_out_old_sensor_data(self) -> None:
        """Bản cũ chép mọi lần đọc cảm biến vào kho tài liệu (~1,9 MB mỗi ngày) mà không nơi nào đọc lại, nên mỗi lần mở
        /zones phải tải cả đống đó. Dữ liệu gốc ở Cassandra và hồ dữ liệu; bản chép giữ thêm 30 ngày ở key riêng."""
        try:
            if self.create_document_store().move_out("sensor_data", OLD_SENSOR_DATA_KEY, ttl_s=30 * 86400):
                logger.info("Đã chuyển nhánh sensor_data khỏi kho tài liệu sang %s", OLD_SENSOR_DATA_KEY)
        except Exception as exc:  # noqa: BLE001 - chỉ làm chậm, không được chặn khởi động
            logger.warning("Chưa chuyển được nhánh sensor_data khỏi kho tài liệu: %s", exc)

    def init_all_services(self) -> None:
        """Khởi tạo tất cả các service."""
        # Không gọi init_database_connections() ở đây nữa vì nó đã được gọi trong lifespan
        self.create_redis_client()
        self._move_out_old_sensor_data()
        self.create_sensor_source()
        logger.info("All services initialized")
