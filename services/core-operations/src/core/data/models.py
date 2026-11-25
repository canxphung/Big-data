"""
Models dữ liệu cho các loại cảm biến và môi trường.
"""
from typing import Dict, Any, Optional, List, Union
from datetime import datetime, timezone
from enum import Enum
from pydantic import BaseModel, Field, validator
from config.sensor_catalog import SENSOR_CATALOG


CATALOG_BY_TYPE = {item['sensor_type']: item for item in SENSOR_CATALOG['sensors']}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    return value

class SensorType(str, Enum):
    """Các loại cảm biến được hỗ trợ."""
    LIGHT = "light"
    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    SOIL_MOISTURE = "soil_moisture"
    CO2 = "co2"
    SOIL_TEMPERATURE = "soil_temperature"
    SOIL_PH = "soil_ph"
    SOIL_EC = "soil_ec"
    WATER_LEVEL = "water_level"
    WATER_FLOW = "water_flow"

class SensorStatus(str, Enum):
    """Trạng thái của cảm biến."""
    NORMAL = "normal"       # Hoạt động bình thường
    WARNING = "warning"     # Cảnh báo (giá trị gần ngưỡng)
    CRITICAL = "critical"   # Nguy hiểm (giá trị vượt ngưỡng)
    UNKNOWN = "unknown"     # Không xác định

class SensorReading(BaseModel):
    """Model cơ bản cho kết quả đọc từ cảm biến."""
    sensor_type: SensorType
    value: float
    raw_value: str = None
    unit: str
    timestamp: datetime = Field(default_factory=utc_now)
    status: SensorStatus = SensorStatus.NORMAL
    quality: str = "valid"
    scope: str = "zone"
    feed_id: Optional[str] = None
    metadata: Dict[str, Any] = {}

    @validator('timestamp', pre=True)
    def normalize_timestamp(cls, value):
        return ensure_utc(value)

    class Config:
        """Cấu hình model."""
        json_encoders = {
            datetime: lambda dt: dt.isoformat()
        }

class CatalogSensorReading(SensorReading):
    """Reading có unit/scope/status suy ra từ catalog chuẩn."""
    unit: Optional[str] = None
    scope: Optional[str] = None
    status: SensorStatus = SensorStatus.UNKNOWN

    @validator('unit', pre=True, always=True)
    def set_catalog_unit(cls, value, values):
        sensor_type = values.get('sensor_type')
        key = getattr(sensor_type, 'value', sensor_type)
        return CATALOG_BY_TYPE.get(key, {}).get('unit', value)

    @validator('scope', pre=True, always=True)
    def set_catalog_scope(cls, value, values):
        sensor_type = values.get('sensor_type')
        key = getattr(sensor_type, 'value', sensor_type)
        return CATALOG_BY_TYPE.get(key, {}).get('scope', value)

    @validator('status', pre=True, always=True)
    def set_catalog_status(cls, status, values):
        sensor_type = values.get('sensor_type')
        key = getattr(sensor_type, 'value', sensor_type)
        rule = CATALOG_BY_TYPE.get(key, {}).get('status_rule', {})
        if rule.get('type') != 'static':
            return status if status in set(SensorStatus) else SensorStatus.UNKNOWN
        value = values.get('value')
        if value is None:
            return SensorStatus.UNKNOWN
        critical_below = rule.get('critical_below')
        critical_above = rule.get('critical_above')
        normal_min = rule.get('normal_min')
        normal_max = rule.get('normal_max')
        if ((critical_below is not None and value < critical_below)
                or (critical_above is not None and value > critical_above)):
            return SensorStatus.CRITICAL
        if ((normal_min is not None and value < normal_min)
                or (normal_max is not None and value > normal_max)):
            return SensorStatus.WARNING
        return SensorStatus.NORMAL

class LightReading(SensorReading):
    """Kết quả đọc từ cảm biến ánh sáng."""
    sensor_type: SensorType = SensorType.LIGHT
    unit: str = "lux"
    
    @validator('status', pre=True, always=True)
    def set_status(cls, status, values):
        """Tự động tính trạng thái dựa trên giá trị."""
        if 'value' not in values:
            return SensorStatus.UNKNOWN
            
        value = values['value']
        if value < 50:  # Ánh sáng quá thấp
            return SensorStatus.CRITICAL
        elif value < 200:  # Ánh sáng thấp
            return SensorStatus.WARNING
        elif value > 10000:  # Ánh sáng quá cao
            return SensorStatus.WARNING
        return SensorStatus.NORMAL

class TemperatureReading(SensorReading):
    """Kết quả đọc từ cảm biến nhiệt độ."""
    sensor_type: SensorType = SensorType.TEMPERATURE
    unit: str = "°C"
    
    @validator('status', pre=True, always=True)
    def set_status(cls, status, values):
        """Tự động tính trạng thái dựa trên giá trị."""
        if 'value' not in values:
            return SensorStatus.UNKNOWN
            
        value = values['value']
        if value < 10 or value > 40:  # Nguy hiểm (kiểm tra trước cảnh báo)
            return SensorStatus.CRITICAL
        elif value < 15 or value > 35:  # Cảnh báo
            return SensorStatus.WARNING
        return SensorStatus.NORMAL

class HumidityReading(SensorReading):
    """Kết quả đọc từ cảm biến độ ẩm không khí."""
    sensor_type: SensorType = SensorType.HUMIDITY
    unit: str = "%"
    
    @validator('status', pre=True, always=True)
    def set_status(cls, status, values):
        """Tự động tính trạng thái dựa trên giá trị."""
        if 'value' not in values:
            return SensorStatus.UNKNOWN
            
        value = values['value']
        if value < 30 or value > 90:  # Nguy hiểm (kiểm tra trước cảnh báo)
            return SensorStatus.CRITICAL
        elif value < 40 or value > 80:  # Cảnh báo
            return SensorStatus.WARNING
        return SensorStatus.NORMAL

class SoilMoistureReading(SensorReading):
    """Kết quả đọc từ cảm biến độ ẩm đất."""
    sensor_type: SensorType = SensorType.SOIL_MOISTURE
    unit: str = "%"
    
    @validator('status', pre=True, always=True)
    def set_status(cls, status, values):
        """Tự động tính trạng thái dựa trên giá trị."""
        if 'value' not in values:
            return SensorStatus.UNKNOWN
            
        value = values['value']
        if value < 20 or value > 90:  # Nguy hiểm (kiểm tra trước cảnh báo)
            return SensorStatus.CRITICAL
        elif value < 30 or value > 80:  # Cảnh báo
            return SensorStatus.WARNING
        return SensorStatus.NORMAL

class EnvironmentSnapshot(BaseModel):
    """
    Tổng hợp dữ liệu môi trường từ nhiều cảm biến tại một thời điểm.
    """
    timestamp: datetime = Field(default_factory=utc_now)
    light: Optional[LightReading] = None
    temperature: Optional[TemperatureReading] = None
    humidity: Optional[HumidityReading] = None
    soil_moisture: Optional[SoilMoistureReading] = None
    co2: Optional[CatalogSensorReading] = None
    soil_temperature: Optional[CatalogSensorReading] = None
    soil_ph: Optional[CatalogSensorReading] = None
    soil_ec: Optional[CatalogSensorReading] = None
    water_level: Optional[CatalogSensorReading] = None
    water_flow: Optional[CatalogSensorReading] = None

    @validator('timestamp', pre=True)
    def normalize_timestamp(cls, value):
        return ensure_utc(value)

    def readings(self) -> List[SensorReading]:
        return [
            reading for sensor_type in SensorType
            if (reading := getattr(self, sensor_type.value)) is not None
        ]
    
    def get_overall_status(self) -> SensorStatus:
        """Tính trạng thái nghiêm trọng nhất trong các cảm biến có dữ liệu."""
        readings = self.readings()
        if any(reading.status == SensorStatus.CRITICAL for reading in readings):
            return SensorStatus.CRITICAL
        if any(reading.status == SensorStatus.WARNING for reading in readings):
            return SensorStatus.WARNING
        return SensorStatus.NORMAL if readings else SensorStatus.UNKNOWN