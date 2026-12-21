// src/utils/bigdataService.js
// API Big Data qua gateway (/api/v1/core-operations/bigdata/*). Hình dạng response theo
// packages/contracts/openapi/bigdata-api.yaml. Không bịa dữ liệu: lỗi được ném ra cho UI hiển thị.
import api from './api';
import { API_ENDPOINTS } from './constants';

const B = API_ENDPOINTS.CORE_OPERATIONS.BIGDATA;
const READINGS_PAGE_LIMIT = 2000; // tối đa của API

// `signal` (AbortSignal, tùy chọn): hủy request khi trang unmount hoặc đổi zone.
export const getCatalog = async (signal) => (await api.get(B.CATALOG, { signal })).data;
export const getZones = async (signal) => (await api.get(B.ZONES, { signal })).data;
export const getZoneLatest = async (gh, zone, signal) => (await api.get(B.ZONE_LATEST(gh, zone), { signal })).data;
export const getZonePump = async (gh, zone, signal) => (await api.get(B.ZONE_PUMP(gh, zone), { signal })).data;
export const getCommand = async (commandId, signal) => (await api.get(B.COMMAND(commandId), { signal })).data;

/**
 * Điểm đo thô trong [from, to), mới nhất trước. Đọc lần lượt các trang theo next_cursor, dừng khi hết
 * hoặc đã có maxPoints điểm (truncated = true). API giới hạn khoảng tối đa 7 ngày.
 */
export async function getReadings({ gh, zone, sensorType, from, to, maxPoints = 20000, signal }) {
  const items = [];
  let cursor = null;
  let unit = null;
  let truncated = false;
  do {
    const params = { gh, sensor_type: sensorType, from: from.toISOString(), to: to.toISOString(), limit: READINGS_PAGE_LIMIT };
    if (zone) params.zone = zone;
    if (cursor) params.cursor = cursor;
    const { data } = await api.get(B.READINGS, { params, signal });
    unit = data.unit;
    items.push(...data.items);
    cursor = data.next_cursor;
    if (cursor && items.length >= maxPoints) {
      truncated = true;
      break;
    }
  } while (cursor);
  return { unit, items, truncated };
}

/**
 * Cửa sổ 1 phút đã chốt (Spark Q3) trong [from, to), mới nhất trước; zone bỏ trống = mọi zone. Đọc hết các trang
 * (trang có thể ít hơn limit khi lọc zone) tới khi hết hoặc đủ maxPoints. API giới hạn khoảng 31 ngày.
 */
export async function getAggregates({ gh, sensorType, zone, from, to, maxPoints = 30000, signal }) {
  const items = [];
  let cursor = null;
  let unit = null;
  let truncated = false;
  do {
    const params = { gh, sensor_type: sensorType, from: from.toISOString(), to: to.toISOString(), limit: 2000 };
    if (zone) params.zone = zone;
    if (cursor) params.cursor = cursor;
    const { data } = await api.get(B.AGGREGATES, { params, signal });
    unit = data.unit;
    items.push(...data.items);
    cursor = data.next_cursor;
    if (cursor && items.length >= maxPoints) {
      truncated = true;
      break;
    }
  } while (cursor);
  return { unit, items, truncated };
}

/** Một trang cảnh báo (Spark Q4) của một nhà kính; trả { alerts, next_cursor }. */
export async function getAlerts({ gh, status = 'all', severity, rule, from, to, limit = 100, cursor, signal }) {
  const params = { gh, status, limit };
  if (severity) params.severity = severity;
  if (rule) params.rule = rule;
  if (from) params.from = from.toISOString();
  if (to) params.to = to.toISOString();
  if (cursor) params.cursor = cursor;
  const { data } = await api.get(B.ALERTS, { params, signal });
  return data;
}

// Giữ cùng khoảng thời gian cho mọi trang, kể cả khi một trang rỗng do lọc ở Cassandra.
export async function getActiveAlerts(gh, signal) {
  const to = new Date();
  const from = new Date(to.getTime() - 7 * 86400e3);
  const alerts = [];
  let cursor;
  do {
    const page = await getAlerts({ gh, signal, from, to, status: 'active', limit: 500, cursor });
    alerts.push(...page.alerts);
    cursor = page.next_cursor;
  } while (cursor);
  return { alerts };
}

/** Thống kê ngày (batch B1): `days` ngày gần nhất tính cả hôm nay, theo giờ địa phương của nhà kính. */
export async function getDailyStats({ gh, sensorType, zone, days = 7, signal }) {
  const params = { gh, sensor_type: sensorType, days };
  if (zone) params.zone = zone;
  return (await api.get(B.DAILY_STATS, { params, signal })).data;
}

/** Metrics pipeline cửa sổ 1 phút; `status` = ok | stale | unavailable. */
export const getPipelineMetrics = async (signal) => (await api.get(B.PIPELINE_METRICS, { signal })).data;

const newIdempotencyKey = () =>
  (typeof crypto !== 'undefined' && crypto.randomUUID) ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`;

/**
 * Lệnh bơm thủ công (actor = user). Trả { command_id, status: 'pending', ... } (202). Mỗi lần bấm một
 * Idempotency-Key mới; axios tự thử lại cùng request sẽ không tạo lệnh thứ hai.
 */
export async function sendPumpCommand(gh, zone, action, durationS) {
  const body = action === 'on' ? { duration_s: durationS } : {};
  const { data } = await api.post(B.PUMP_ACTION(gh, zone, action), body,
    { headers: { 'Idempotency-Key': newIdempotencyKey() } });
  return data;
}

/** Thông điệp lỗi dễ đọc, kể cả 409 của core (detail là object có holder/until). */
export function errorMessage(error) {
  const detail = error?.originalError?.detail;
  if (detail && typeof detail === 'object' && !Array.isArray(detail) && detail.message) return detail.message;
  return error?.message || 'Lỗi không xác định';
}
