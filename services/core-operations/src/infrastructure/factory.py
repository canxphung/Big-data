"""
Factory để khởi tạo các thành phần chính của ứng dụng.
"""
import logging
import os
from typing import Dict, Optional, Union
from .config.config_loader import ConfigLoader
from .database import RedisClient, FirebaseClient
from .database.redis_document_store import RedisDocumentStore
from src.adapters.cloud.adafruit.bigdata_adapter import BigDataAdafruitAdapter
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
        
    def create_firebase_client(self, base_path: str = "") -> Union[FirebaseClient, RedisDocumentStore]:
        """
        Tạo và trả về FirebaseClient hoặc RedisDocumentStore khi ở chế độ Big Data.
        
        Args:
            base_path: Đường dẫn cơ sở trong database
            
        Returns:
            FirebaseClient hoặc RedisDocumentStore instance
        """
        service_key = f'firebase_client_{base_path}'
        if service_key not in self.services:
            if base_path is None:
                base_path = ""

            data_source = os.getenv("DATA_SOURCE", "adafruit").lower()
            if data_source == "bigdata":
                self.services[service_key] = RedisDocumentStore(base_path)
                logger.info(f"Using RedisDocumentStore for '{base_path}' (DATA_SOURCE={data_source})")
                return self.services[service_key]

            # Khi chạy mode legacy có credentials thật
            _ = get_firebase_db_reference("")
            self.services[service_key] = FirebaseClient(base_path)
            logger.info(f"Created Firebase client with base path: '{base_path}'")
        return self.services[service_key]
        
    def create_adafruit_client(self):
        """
        Tạo và trả về AdafruitIOClient hoặc BigDataAdafruitAdapter.
        
        Returns:
            AdafruitIOClient hoặc BigDataAdafruitAdapter instance
        """
        if 'adafruit_client' not in self.services:
            data_source = os.getenv("DATA_SOURCE", "adafruit").lower()
            if data_source == "bigdata":
                self.services['adafruit_client'] = BigDataAdafruitAdapter()
                logger.info("Using BigDataAdafruitAdapter (DATA_SOURCE=bigdata)")
            else:
                from src.adapters.cloud.adafruit import AdafruitIOClient
                credentials = self.config_loader.get_adafruit_credentials()
                self.services['adafruit_client'] = AdafruitIOClient(
                    username=credentials['username'],
                    key=credentials['key']
                )
                logger.info("Created Adafruit IO client")
        return self.services['adafruit_client']
        
    def init_all_services(self) -> None:
        """Khởi tạo tất cả các service."""
        # Không gọi init_database_connections() ở đây nữa vì nó đã được gọi trong lifespan
        self.create_redis_client()
        self.create_firebase_client()
        self.create_adafruit_client()
        logger.info("All services initialized")
