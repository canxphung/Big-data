import { AlertTriangle, CheckCircle, Clock, ShieldAlert } from 'lucide-react';
import { statusStyle } from '../pages/Zones/zoneFormat';

export const PRIMARY_SENSOR_TYPES = ['temperature', 'humidity', 'light', 'soil_moisture'];

const STATUS_ICON = {
  normal: CheckCircle,
  optimal: CheckCircle,
  warning: AlertTriangle,
  critical: ShieldAlert,
  unknown: Clock,
};

export function sensorStatusPresentation(status = 'unknown') {
  const normalized = status === 'optimal' ? 'normal' : status;
  const style = statusStyle(normalized);
  return {
    ...style,
    icon: STATUS_ICON[status] || STATUS_ICON.unknown,
    label: normalized === 'unknown' || !['normal', 'warning', 'critical'].includes(normalized)
      ? 'Chưa có'
      : style.label,
  };
}

export function sensorCards(catalog, sensors, types = PRIMARY_SENSOR_TYPES) {
  const definitions = Object.fromEntries((catalog?.sensors || []).map((item) => [item.sensor_type, item]));
  return types.map((type) => {
    const definition = definitions[type];
    const sensor = sensors[type] || null;
    const rawValue = sensor?.value;
    const numericValue = rawValue === null || rawValue === undefined ? NaN : Number(rawValue);
    const timestamp = sensor?.timestamp ? new Date(sensor.timestamp) : null;
    const validTimestamp = timestamp && !Number.isNaN(timestamp.getTime()) ? timestamp : null;
    return {
      type,
      title: definition?.label || type.replace(/_/g, ' '),
      value: Number.isFinite(numericValue) ? numericValue.toLocaleString('vi-VN', { maximumFractionDigits: 2 }) : null,
      sub: definition?.unit || sensor?.unit || '',
      detail: definition?.description || `Dữ liệu ${definition?.label || type} từ pipeline.`,
      feedId: sensor?.feedId || null,
      date: validTimestamp?.toLocaleDateString('vi-VN') || '—',
      time: validTimestamp?.toLocaleTimeString('vi-VN') || '—',
      status: sensor?.status || 'unknown',
      analysis: sensor?.analysis || null,
      metadata: sensor?.metadata || null,
      stale: Boolean(sensor?.isStale),
      recommendations: sensor?.analysis?.recommendations || [],
    };
  });
}
