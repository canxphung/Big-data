// src/pages/Zones/zoneFormat.js
// Màu theo status, định dạng giá trị/thời gian và giảm mẫu cho biểu đồ.

import { ZONE_SERIES_COLORS } from '../../utils/chartTheme';

export const STATUS_STYLE = {
  normal: {
    chip: 'bg-status-ok-bg text-status-ok-text border-status-ok-border',
    dot: 'bg-status-ok',
    bg: 'bg-status-ok-bg',
    border: 'border-status-ok-border',
    text: 'text-status-ok-text',
    label: 'Bình thường',
  },
  warning: {
    chip: 'bg-status-warning-bg text-status-warning-text border-status-warning-border',
    dot: 'bg-status-warning',
    bg: 'bg-status-warning-bg',
    border: 'border-status-warning-border',
    text: 'text-status-warning-text',
    label: 'Cảnh báo',
  },
  critical: {
    chip: 'bg-status-critical-bg text-status-critical-text border-status-critical-border',
    dot: 'bg-status-critical',
    bg: 'bg-status-critical-bg',
    border: 'border-status-critical-border',
    text: 'text-status-critical-text',
    label: 'Nguy hiểm',
  },
  unknown: {
    chip: 'bg-status-stale-bg text-status-stale-text border-status-stale-border',
    dot: 'bg-status-stale',
    bg: 'bg-status-stale-bg',
    border: 'border-status-stale-border',
    text: 'text-status-stale-text',
    label: 'Không rõ',
  },
};

const SEVERITY = { critical: 3, warning: 2, normal: 1, unknown: 0 };

export const statusStyle = (status) => STATUS_STYLE[status] || STATUS_STYLE.unknown;

/** Trạng thái nặng nhất trong các reading còn mới (bỏ qua reading null hoặc stale). */
export function worstStatus(readings) {
  let worst = null;
  for (const reading of Object.values(readings || {})) {
    if (!reading || reading.is_stale) continue;
    if (worst === null || SEVERITY[reading.status] > SEVERITY[worst]) worst = reading.status;
  }
  return worst || 'unknown';
}

const DECIMALS = { temperature: 1, humidity: 0, light: 0, soil_moisture: 1, co2: 0, soil_temperature: 1,
  soil_ph: 2, soil_ec: 2, water_level: 0, water_flow: 1 };

export function formatValue(sensorType, value) {
  if (value === null || value === undefined) return '—';
  return Number(value).toLocaleString('vi-VN', {
    minimumFractionDigits: DECIMALS[sensorType] ?? 1, maximumFractionDigits: DECIMALS[sensorType] ?? 1,
  });
}

export function formatAge(seconds) {
  if (seconds === null || seconds === undefined) return '';
  if (seconds < 60) return `${Math.round(seconds)} giây trước`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} phút trước`;
  return `${Math.round(seconds / 3600)} giờ trước`;
}

export function timeFormatter(timeZone, withDate = false) {
  const fmt = new Intl.DateTimeFormat('vi-VN', {
    timeZone, hour: '2-digit', minute: '2-digit', ...(withDate ? { day: '2-digit', month: '2-digit' } : { second: '2-digit' }),
  });
  return (value) => (value ? fmt.format(new Date(value)) : '—');
}

/**
 * Chèn điểm rỗng vào chỗ mất dữ liệu (khoảng cách > 10 lần khoảng cách trung vị) để biểu đồ đứt nét ở đó,
 * thay vì nối thẳng như thể có dữ liệu.
 */
export function breakGaps(points) {
  if (points.length < 3) return points;
  const deltas = points.slice(1).map((p, i) => p.t - points[i].t).sort((a, b) => a - b);
  const limit = 10 * deltas[Math.floor(deltas.length / 2)];
  const out = [points[0]];
  for (let i = 1; i < points.length; i += 1) {
    if (points[i].t - points[i - 1].t > limit) {
      out.push({ t: (points[i].t + points[i - 1].t) / 2, avg: null, min: null, max: null });
    }
    out.push(points[i]);
  }
  return out;
}

/**
 * Giảm số điểm cho biểu đồ: chia trục thời gian thành `buckets` khoảng đều, mỗi khoảng lấy trung bình,
 * min, max. Ít điểm hơn `buckets` thì giữ nguyên. Đầu vào mới nhất trước (như API); đầu ra cũ trước,
 * có điểm rỗng ở chỗ mất dữ liệu.
 */
export function downsample(items, buckets = 600) {
  const points = items.map((item) => ({ t: Date.parse(item.event_time), v: item.value })).reverse();
  if (points.length <= buckets) return breakGaps(points.map((p) => ({ t: p.t, avg: p.v, min: p.v, max: p.v })));
  const start = points[0].t;
  const width = (points[points.length - 1].t - start) / buckets || 1;
  const groups = new Map();
  for (const p of points) {
    const index = Math.min(buckets - 1, Math.floor((p.t - start) / width));
    const group = groups.get(index) || { sum: 0, n: 0, min: Infinity, max: -Infinity, t: start + (index + 0.5) * width };
    group.sum += p.v;
    group.n += 1;
    group.min = Math.min(group.min, p.v);
    group.max = Math.max(group.max, p.v);
    groups.set(index, group);
  }
  return breakGaps([...groups.values()].map((g) => ({ t: g.t, avg: g.sum / g.n, min: g.min, max: g.max })));
}

/**
 * Cửa sổ 1 phút từ /aggregates (mới nhất trước) → điểm biểu đồ (cũ trước). Nhiều hơn `buckets` cửa sổ thì gộp theo
 * khoảng thời gian đều: trung bình có trọng số theo count, min của min, max của max. Có điểm rỗng ở chỗ mất dữ liệu.
 */
export function bucketizeAggregates(items, buckets = 600) {
  const points = items.map((w) => ({ t: Date.parse(w.window_start) + 30000, avg: w.avg, min: w.min, max: w.max,
    n: w.count || 1 })).reverse();
  if (points.length <= buckets) return breakGaps(points.map(({ t, avg, min, max }) => ({ t, avg, min, max })));
  const start = points[0].t;
  const width = (points[points.length - 1].t - start) / buckets || 1;
  const groups = new Map();
  for (const p of points) {
    const index = Math.min(buckets - 1, Math.floor((p.t - start) / width));
    const g = groups.get(index) || { sum: 0, n: 0, min: Infinity, max: -Infinity, t: start + (index + 0.5) * width };
    g.sum += p.avg * p.n;
    g.n += p.n;
    g.min = Math.min(g.min, p.min);
    g.max = Math.max(g.max, p.max);
    groups.set(index, g);
  }
  return breakGaps([...groups.values()].map((g) => ({ t: g.t, avg: g.sum / g.n, min: g.min, max: g.max })));
}

export const RULE_LABEL = {
  threshold: 'Vượt ngưỡng', out_of_range: 'Ngoài khoảng hợp lệ', stuck_sensor: 'Cảm biến đứng giá trị',
  device_silent: 'Mất tín hiệu', pump_no_flow: 'Bơm chạy không có nước', leak: 'Nghi rò rỉ',
};

export function formatRuleLabel(rule) {
  return RULE_LABEL[rule] || rule || 'Cảnh báo';
}

export function formatAlertNumber(value) {
  if (value === null || value === undefined || value === '') return null;
  const numeric = Number(value);
  if (Number.isNaN(numeric)) return null;
  return numeric.toLocaleString('vi-VN', { maximumFractionDigits: 2 });
}

export function formatAlertMessage(alert, sensors = {}) {
  if (!alert) return '';
  if (!alert.sensor_type && !alert.rule) {
    return alert.message || alert.details || statusStyle(alert.severity).label;
  }
  const def = sensors[alert.sensor_type];
  const sensorLabel = def?.label || alert.sensor_type;
  const unit = def?.unit || '';
  const ruleText = (RULE_LABEL[alert.rule] || alert.rule || '').toLowerCase();
  const valueText = formatAlertNumber(alert.value);
  const thresholdText = formatAlertNumber(alert.threshold);
  const parts = [`${sensorLabel}${ruleText ? `: ${ruleText}` : ''}`];
  if (valueText !== null) {
    parts.push(`giá trị ${valueText}${unit ? ` ${unit}` : ''}`);
  }
  if (thresholdText !== null) {
    parts.push(`ngưỡng ${thresholdText}${unit ? ` ${unit}` : ''}`);
  }
  const suffix = alert.severity === 'critical' ? ' (nguy hiểm)' : '';
  return `${parts.join(', ')}${suffix}`;
}

// Màu phân biệt từng zone trên biểu đồ so sánh (từ chartTheme dùng chung).
export const ZONE_COLORS = ZONE_SERIES_COLORS;
