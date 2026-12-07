// src/utils/sensorTypes.js

export const SensorStatus = {
  NORMAL: 'normal',
  WARNING: 'warning',
  CRITICAL: 'critical',
  ERROR: 'error',
  UNKNOWN: 'unknown',
  OPTIMAL: 'optimal',
  WARNING_HIGH: 'warning_high',
  WARNING_LOW: 'warning_low',
  CRITICAL_HIGH: 'critical_high',
  CRITICAL_LOW: 'critical_low'
};

export const SensorType = {
  TEMPERATURE: 'temperature',
  MOISTURE: 'moisture',
  LIGHT: 'light',
  SOIL: 'soil'
};

export const SensorUnit = {
  TEMPERATURE: '°C',
  MOISTURE: '%',
  LIGHT: 'Lux',
  SOIL: '%'
};

const SENSOR_PRESENTATION = {
  temperature: { name: 'Nhiệt độ', unit: '°C' },
  moisture: { name: 'Độ ẩm không khí', unit: '%' },
  humidity: { name: 'Độ ẩm không khí', unit: '%' },
  light: { name: 'Ánh sáng', unit: 'Lux' },
  soil: { name: 'Độ ẩm đất', unit: '%' },
  soil_moisture: { name: 'Độ ẩm đất', unit: '%' },
};

export const getSensorConfig = (sensorType) => SENSOR_PRESENTATION[sensorType] || {
  name: sensorType, unit: '',
};

export const getStatusColor = (status) => {
  switch (status) {
    case SensorStatus.OPTIMAL:
    case SensorStatus.NORMAL:
      return 'text-green-600';
    case SensorStatus.WARNING:
    case SensorStatus.WARNING_HIGH:
    case SensorStatus.WARNING_LOW:
      return 'text-yellow-600';
    case SensorStatus.CRITICAL:
    case SensorStatus.CRITICAL_HIGH:
    case SensorStatus.CRITICAL_LOW:
      return 'text-red-600';
    case SensorStatus.ERROR:
      return 'text-red-700';
    default:
      return 'text-gray-500';
  }
};

export const getStatusBgColor = (status) => {
  switch (status) {
    case SensorStatus.OPTIMAL:
    case SensorStatus.NORMAL:
      return 'bg-green-50';
    case SensorStatus.WARNING:
    case SensorStatus.WARNING_HIGH:
    case SensorStatus.WARNING_LOW:
      return 'bg-yellow-50';
    case SensorStatus.CRITICAL:
    case SensorStatus.CRITICAL_HIGH:
    case SensorStatus.CRITICAL_LOW:
      return 'bg-red-50';
    case SensorStatus.ERROR:
      return 'bg-red-100';
    default:
      return 'bg-gray-50';
  }
};