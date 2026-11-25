"""
Factory để khởi tạo các thành phần chính của ứng dụng.
"""
import logging
import os
from typing import Any, Dict
from .config.config_loader import ConfigLoader
from .database import RedisClient, FirebaseClient
from .database.redis_document_store import RedisDocumentStore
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

    def create_time_series_repository(self) -> TimeSeriesRepository:
        if 'time_series_repository' not in self.services:
            if self.data_source != "bigdata":
                raise DependencyUnavailable("TimeSeriesRepository chỉ có ở DATA_SOURCE=bigdata")
            self.services['time_series_repository'] = RedisLatestRepository(
                lambda: self.create_redis_client().redis)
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
