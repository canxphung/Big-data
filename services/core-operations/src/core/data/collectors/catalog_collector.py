"""Collector dùng chung cho các cảm biến được định nghĩa trong catalog."""
from typing import Dict, Any

from config.sensor_catalog import SENSOR_CATALOG
from src.core.data.models import CatalogSensorReading, SensorType
from .base_collector import BaseCollector


CATALOG_BY_TYPE = {item['sensor_type']: item for item in SENSOR_CATALOG['sensors']}


class CatalogCollector(BaseCollector[CatalogSensorReading]):
    def __init__(self, sensor_type: SensorType, **dependencies):
        super().__init__(sensor_type, feed_key=sensor_type.value, **dependencies)
        definition = CATALOG_BY_TYPE[sensor_type.value]
        self.stale_threshold = definition['stale_after_s']
        self.max_stale_age = max(self.stale_threshold * 3, self.stale_threshold + 1)
        self.cache_ttl = self.max_stale_age

    def process_raw_data(self, raw_data: Dict[str, Any]) -> CatalogSensorReading:
        value, raw_value = self.parse_value(raw_data.get('value'))
        sensor_type = self.sensor_type.value
        definition = CATALOG_BY_TYPE[sensor_type]
        return CatalogSensorReading(
            sensor_type=self.sensor_type,
            value=value,
            raw_value=raw_value,
            timestamp=self.parse_timestamp(raw_data.get('created_at')),
            status=raw_data.get('status', 'unknown'),
            quality=raw_data.get('quality', 'valid'),
            scope=definition['scope'],
            feed_id=raw_data.get('id'),
            metadata={
                'feed_key': self.feed_key,
                'source': raw_data.get('source') or 'unknown',
                'scope': definition['scope'],
            },
        )

    def _get_reading_class(self):
        return CatalogSensorReading
