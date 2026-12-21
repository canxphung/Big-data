import api from './api';
import { API_ENDPOINTS } from './constants';
import { SensorStatus } from './sensorTypes';
import { getCatalog, getReadings, getAggregates, getZoneLatest, getZones } from './bigdataService';

const BACKEND_TYPES = { moisture: 'humidity', soil: 'soil_moisture' };
const STATUS_RANK = { unknown: 0, normal: 1, warning: 2, critical: 3 };

const backendType = (type) => BACKEND_TYPES[type] || type;
const validDate = (value) => {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
};

async function resolveZone(gh, zone, signal) {
  if (gh && zone) return { gh, zone, topology: null };
  const topology = await getZones(signal);
  for (const greenhouse of topology.greenhouses || []) {
    if (greenhouse.zones?.length) {
      return { gh: greenhouse.greenhouse_id, zone: greenhouse.zones[0].zone_id, topology };
    }
  }
  return { gh: null, zone: null, topology };
}

function transformLatest(catalog, latest, gh, zone) {
  const definitions = Object.fromEntries((catalog?.sensors || []).map((item) => [item.sensor_type, item]));
  const readings = latest?.readings || {};
  const sensors = {};
  let latestEventTime = null;
  let overallStatus = SensorStatus.UNKNOWN;

  Object.entries(readings).forEach(([type, reading]) => {
    const definition = definitions[type];
    const eventTime = validDate(reading?.event_time);
    if (eventTime && (!latestEventTime || eventTime > latestEventTime)) latestEventTime = eventTime;
    if (reading && !reading.is_stale && (STATUS_RANK[reading.status] || 0) > (STATUS_RANK[overallStatus] || 0)) {
      overallStatus = reading.status;
    }
    const sensor = {
      value: reading?.value ?? null,
      unit: definition?.unit || reading?.unit || '',
      status: reading?.is_stale ? SensorStatus.UNKNOWN : (reading?.status || SensorStatus.UNKNOWN),
      timestamp: reading?.event_time || null,
      served_at: reading?.served_at || null,
      sensor_type: type,
      analysis: reading?.analysis || null,
      feedId: reading?.device_id || null,
      metadata: reading?.metadata || null,
      isStale: Boolean(reading?.is_stale),
      ageSeconds: reading?.age_seconds ?? null,
      scope: reading?.scope || definition?.scope || null,
    };
    sensors[type] = sensor;
  });

  if (sensors.humidity) sensors.moisture = { ...sensors.humidity, sensor_type: 'moisture' };
  if (sensors.soil_moisture) sensors.soil = { ...sensors.soil_moisture, sensor_type: 'soil' };

  return {
    sensors,
    overall_status: overallStatus,
    analysis_summary: latest?.analysis_summary || null,
    irrigation_recommendation: latest?.irrigation_recommendation || null,
    timestamp: latestEventTime?.toISOString() || null,
    served_at: latest?.served_at || null,
    source: 'bigdata',
    greenhouse_id: gh,
    zone_id: zone,
    is_stale: Boolean(latest?.is_stale),
    empty: Object.keys(readings).length === 0,
  };
}

class SensorService {
  constructor() {
    this.cache = new Map();
    this.cacheTimeout = 30000;
    this.subscribers = [];
  }

  subscribe(callback) {
    this.subscribers.push(callback);
    return () => {
      this.subscribers = this.subscribers.filter((cb) => cb !== callback);
    };
  }

  notifySubscribers(data) {
    this.subscribers.forEach((callback) => callback(data));
  }

  getCacheKey(type, params = {}) {
    return `${type}_${JSON.stringify(params)}`;
  }

  isCacheValid(key) {
    const cached = this.cache.get(key);
    return Boolean(cached && Date.now() - cached.timestamp < this.cacheTimeout);
  }

  getFromCache(key) {
    return this.cache.get(key)?.data || null;
  }

  setCache(key, data) {
    this.cache.set(key, { data, timestamp: Date.now() });
  }

  clearCache() {
    this.cache.clear();
  }

  getCacheStats() {
    const entries = [];
    this.cache.forEach((value, key) => {
      entries.push({ key, age: Date.now() - value.timestamp, expired: !this.isCacheValid(key) });
    });
    return { size: this.cache.size, entries };
  }

  attachStaleData(error, cacheKey) {
    const cachedData = this.getFromCache(cacheKey);
    if (cachedData) error.staleData = { ...cachedData, is_stale: true, stale: true };
    return error;
  }

  async fetchCurrentSensorData(forceRefresh = false, options = {}) {
    if (typeof forceRefresh === 'object') {
      options = forceRefresh;
      forceRefresh = false;
    }
    const { gh, zone, signal } = options;
    const cacheKey = this.getCacheKey('current', { gh, zone });
    if (!forceRefresh && this.isCacheValid(cacheKey)) return this.getFromCache(cacheKey);

    try {
      const [catalog, selected] = await Promise.all([getCatalog(signal), resolveZone(gh, zone, signal)]);
      if (!selected.gh || !selected.zone) {
        return {
          sensors: {}, overall_status: SensorStatus.UNKNOWN, analysis_summary: null,
          irrigation_recommendation: null, timestamp: null, served_at: null, source: 'bigdata',
          greenhouse_id: null, zone_id: null, is_stale: false, empty: true,
        };
      }
      const latest = await getZoneLatest(selected.gh, selected.zone, signal);
      const data = transformLatest(catalog, latest, selected.gh, selected.zone);
      this.setCache(cacheKey, data);
      this.notifySubscribers(data);
      return data;
    } catch (error) {
      throw this.attachStaleData(error, cacheKey);
    }
  }

  async fetchSeriesHistory(options = {}) {
    const {
      gh, zone, sensorType: requestedType, hours = 24, from, to, signal,
    } = options;
    const sensorType = backendType(requestedType);
    const windowTo = to instanceof Date ? to : (to ? new Date(to) : new Date());
    const windowFrom = from instanceof Date ? from : (from ? new Date(from) : new Date(windowTo.getTime() - hours * 3600e3));
    const result = hours <= 6
      ? await getReadings({ gh, zone, sensorType, from: windowFrom, to: windowTo, signal })
      : await getAggregates({ gh, zone, sensorType, from: windowFrom, to: windowTo, signal });
    const items = [...result.items].reverse();
    const timestamps = items.map((item) => item.event_time || item.window_start);
    const values = items.map((item) => item.value ?? item.avg ?? null);
    const latestTimestamp = timestamps.length ? [...timestamps].sort().at(-1) : null;
    return {
      sensorType: requestedType,
      timestamps,
      values,
      unit: result.unit,
      truncated: result.truncated,
      from: windowFrom.toISOString(),
      to: windowTo.toISOString(),
      latestTimestamp,
    };
  }

  async fetchHistoricalData(options = {}) {
    const {
      hours = 24, sensorTypes = ['temperature', 'moisture', 'light', 'soil'],
      forceRefresh = false, gh, zone, signal,
    } = options;
    const cacheKey = this.getCacheKey('history', { hours, sensorTypes, gh, zone });
    if (!forceRefresh && this.isCacheValid(cacheKey)) return this.getFromCache(cacheKey);

    try {
      const selected = await resolveZone(gh, zone, signal);
      if (!selected.gh || !selected.zone) {
        return { chartData: {}, timestamp: null, source: 'bigdata', period_hours: hours, empty: true };
      }
      const to = new Date();
      const from = new Date(to.getTime() - hours * 3600e3);
      const results = await Promise.all(sensorTypes.map(async (requestedType) => {
        const sensorType = backendType(requestedType);
        const result = hours <= 6
          ? await getReadings({ gh: selected.gh, zone: selected.zone, sensorType, from, to, signal })
          : await getAggregates({ gh: selected.gh, zone: selected.zone, sensorType, from, to, signal });
        const items = [...result.items].reverse();
        const timestamps = items.map((item) => item.event_time || item.window_start);
        return [requestedType, {
          labels: timestamps.map((value) => validDate(value)?.toLocaleString('vi-VN', {
            day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
          }) || '—'),
          timestamps,
          values: items.map((item) => item.value ?? item.avg ?? null),
          unit: result.unit,
          truncated: result.truncated,
        }];
      }));
      const chartData = Object.fromEntries(results);
      const allTimes = Object.values(chartData).flatMap((chart) => chart.timestamps);
      const latestTime = allTimes.sort().at(-1) || null;
      const data = {
        chartData, timestamp: latestTime, source: 'bigdata', period_hours: hours,
        greenhouse_id: selected.gh, zone_id: selected.zone, empty: allTimes.length === 0,
      };
      this.setCache(cacheKey, data);
      return data;
    } catch (error) {
      throw this.attachStaleData(error, cacheKey);
    }
  }

  async analyzeSensor(sensorType, collectFresh = false) {
    const endpoint = API_ENDPOINTS.CORE_OPERATIONS.SENSORS.ANALYZE_SPECIFIC(backendType(sensorType));
    const response = await api.get(endpoint, { params: { collect_fresh: collectFresh } });
    return response.data;
  }

  getRecommendation() {
    return null;
  }
}

const sensorService = new SensorService();
export default sensorService;
