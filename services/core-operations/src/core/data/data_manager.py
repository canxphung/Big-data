"""
Quản lý thu thập dữ liệu từ tất cả các cảm biến.
"""
import json
import logging
import os
import time
import threading
from typing import Dict, Any, Optional
from datetime import datetime, timezone

from src.core.data.models import SensorType, SensorReading, EnvironmentSnapshot
from src.core.data.collectors import (
    CatalogCollector,
    LightCollector,
    TemperatureCollector,
    HumidityCollector,
    SoilMoistureCollector
)

logger = logging.getLogger(__name__)

class DataManager:
    """
    Quản lý thu thập dữ liệu từ tất cả các cảm biến và tạo snapshot của môi trường.
    """
    
    _instance = None
    
    def __new__(cls, *args, **kwargs):
        """Singleton pattern. Tham số chỉ dùng ở lần khởi tạo đầu (xem __init__)."""
        if cls._instance is None:
            cls._instance = super(DataManager, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self, collectors=None, redis_client=None, config=None):
        """Khởi tạo DataManager.

        ``collectors`` (dict SensorType → collector) inject được; mặc định tạo các
        collector chuẩn, tự lấy SensorSource/DocumentStore từ ServiceFactory.
        """
        if self._initialized:
            return
            
        logger.info("Initializing DataManager")
        
        # Khởi tạo factory và config (lazy import để tránh circular import)
        from src.infrastructure import get_service_factory
        factory = get_service_factory()
        self.config = config or factory.get_config_loader()
        self.redis_client = redis_client or factory.create_redis_client()
        data_source = str(self.config.get('data_source', os.getenv('DATA_SOURCE', 'adafruit'))).lower()

        if collectors is None:
            legacy_collectors = {
                SensorType.LIGHT: LightCollector,
                SensorType.TEMPERATURE: TemperatureCollector,
                SensorType.HUMIDITY: HumidityCollector,
                SensorType.SOIL_MOISTURE: SoilMoistureCollector,
            }
            selected_types = list(SensorType) if data_source == 'bigdata' else list(legacy_collectors)
            self.collectors = {
                sensor_type: legacy_collectors.get(sensor_type, CatalogCollector)(
                    **({'sensor_type': sensor_type} if sensor_type not in legacy_collectors else {})
                )
                for sensor_type in selected_types
            }
        else:
            self.collectors = collectors
        
        self.last_collection_time = {sensor_type: None for sensor_type in self.collectors}
        self.max_data_age = self.config.get('data.max_age_seconds', 300)
        
        self.collection_lock = threading.Lock()
        self.background_thread = None
        self.is_collecting = False
        self.collection_interval = 60

        self._snapshot_cache_key = "environment:snapshot:latest"
        default_ttl = 3 if data_source == 'bigdata' else 120
        self._snapshot_cache_ttl = int(self.config.get('data.snapshot_cache_ttl', default_ttl))
        
        self._initialized = True
        logger.info(f"DataManager initialized (max_data_age: {self.max_data_age}s)")
    
    def collect_all_latest_data(self) -> Dict[SensorType, SensorReading]:
        """
        Thu thập dữ liệu mới nhất từ tất cả các cảm biến.
        
        Returns:
            Dict mapping sensor type to sensor reading
        """
        with self.collection_lock:
            results = {}
            
            for sensor_type, collector in self.collectors.items():
                try:
                    reading = collector.collect_latest_data()
                    if reading:
                        results[sensor_type] = reading
                        self.last_collection_time[sensor_type] = datetime.now(timezone.utc)
                except Exception as e:
                    logger.error(f"Error collecting data from {sensor_type}: {str(e)}")
                    
            return results
    
    def is_data_stale(self, reading: Optional[SensorReading]) -> bool:
        """
        Kiểm tra xem dữ liệu có quá cũ không.
        
        Args:
            reading: Đọc từ cảm biến cần kiểm tra
            
        Returns:
            bool: True nếu dữ liệu quá cũ hoặc không tồn tại
        """
        if not reading or not reading.timestamp:
            return True
            
        # Tính thời gian đã trôi qua kể từ khi đọc
        time_diff = (datetime.now(timezone.utc) - reading.timestamp).total_seconds()
        return time_diff > self.max_data_age
    
    def get_latest_readings(self) -> Dict[SensorType, SensorReading]:
        """
        Lấy giá trị mới nhất từ cache cho tất cả các cảm biến.
        
        Returns:
            Dict mapping sensor type to sensor reading
        """
        results = {}
        
        for sensor_type, collector in self.collectors.items():
            try:
                reading = collector.get_latest_reading_from_cache()
                if reading and not self.is_data_stale(reading):
                    results[sensor_type] = reading
                    # Cập nhật thời gian đọc gần nhất
                    self.last_collection_time[sensor_type] = reading.timestamp
                else:
                    logger.debug(f"No valid reading for {sensor_type} in cache or data is stale")
            except Exception as e:
                logger.error(f"Error getting latest reading for {sensor_type}: {str(e)}")
                
        return results
    
    def get_environment_snapshot(self, collect_if_needed: bool = True, 
                           force_collection: bool = False) -> EnvironmentSnapshot:
        """
        Lấy snapshot với caching.
        """
        from src.infrastructure.monitoring.performance_monitor import monitor_performance
        
        # Check snapshot cache first
        if not force_collection:
            cached = self._get_cached_snapshot()
            if cached:
                return cached
        
        # Lấy từ individual collectors (sẽ dùng cache của chúng)
        with self.collection_lock:
            readings = {}
            missing = []
            
            for sensor_type, collector in self.collectors.items():
                reading = collector.get_latest_reading_from_cache()
                if reading:
                    age = (datetime.now(timezone.utc) - reading.timestamp).total_seconds()
                    if age <= collector.stale_threshold:
                        readings[sensor_type] = reading
                    else:
                        missing.append(sensor_type)
                else:
                    missing.append(sensor_type)
            
            if missing and collect_if_needed:
                logger.info(f"Collecting missing sensors: {missing}")
                for sensor_type in missing:
                    reading = self.collectors[sensor_type].collect_latest_data()
                    if reading:
                        readings[sensor_type] = reading
        
        snapshot = EnvironmentSnapshot(
            timestamp=datetime.now(timezone.utc),
            **{sensor_type.value: reading for sensor_type, reading in readings.items()}
        )
        self._cache_snapshot(snapshot)
        return snapshot

    def _get_cached_snapshot(self) -> Optional[EnvironmentSnapshot]:
        """Get cached snapshot."""
        try:
            data = self.redis_client.get(self._snapshot_cache_key)
            if not data:
                return None
            snapshot = EnvironmentSnapshot(**data)
            age = (datetime.now(timezone.utc) - snapshot.timestamp).total_seconds()
            if age < self._snapshot_cache_ttl:
                logger.debug(f"Using cached snapshot (age: {age:.1f}s)")
                return snapshot
        except Exception as e:
            logger.error(f"Error getting cached snapshot: {e}")
        return None

    def _cache_snapshot(self, snapshot: EnvironmentSnapshot):
        """Cache snapshot."""
        try:
            self.redis_client.set(
                self._snapshot_cache_key,
                json.loads(snapshot.json()),
                expire=self._snapshot_cache_ttl
            )
        except Exception as e:
            logger.error(f"Error caching snapshot: {e}")
    def start_background_collection(self, interval: int = None) -> bool:
        """Start background collection với dynamic interval."""
        if self.is_collecting:
            return False
            
        self.is_collecting = True
        
        def collection_worker():
            from config.intervals_config import get_dynamic_interval
            
            logger.info("Starting optimized background collection")
            
            while self.is_collecting:
                try:
                    # Get dynamic interval
                    current_interval = interval or get_dynamic_interval("sensor_data")
                    logger.debug(f"Using interval: {current_interval}s")
                    
                    # Collect với cache-first strategy
                    start = time.time()
                    
                    # Không force refresh, dùng cache
                    snapshot = self.get_environment_snapshot(
                        collect_if_needed=True,
                        force_collection=False
                    )
                    
                    duration = time.time() - start
                    if duration > 2.0:
                        logger.warning(f"Slow collection: {duration:.2f}s")
                    
                except Exception as e:
                    logger.error(f"Collection error: {e}")
                    
                # Sleep với dynamic interval
                for _ in range(current_interval):
                    if not self.is_collecting:
                        break
                    time.sleep(1)
        
        self.background_thread = threading.Thread(target=collection_worker, daemon=True)
        self.background_thread.start()
        
        return True
    
    def stop_background_collection(self) -> bool:
        """
        Dừng thu thập dữ liệu ngầm.
        
        Returns:
            bool: Thành công hay thất bại
        """
        if not self.is_collecting:
            logger.warning("Background collection is not running")
            return False
            
        self.is_collecting = False
        
        if self.background_thread:
            self.background_thread.join(timeout=5.0)
            
        logger.info("Background data collection stopped")
        return True

# Giữ tên cũ cho caller ngoài repo; mọi instance dùng chung cache TTL và singleton.
OptimizedDataManager = DataManager
