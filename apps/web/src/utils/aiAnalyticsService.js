// utils/aiAnalyticsService.js
import api from "./api";
import { API_ENDPOINTS, ERROR_MESSAGES } from "./constants";
import {
  FALLBACK_SENSORS,
  fetchCatalogWithFallback,
  fetchZonesWithFallback,
  isAbortError,
  normalizeCatalogPayload,
  normalizeGreenhouseId,
  normalizeZoneId,
  normalizeZonesPayload,
} from "./aiChatService";

export function validateDateRange(startDate = "", endDate = "") {
  const start = typeof startDate === "string" ? startDate.trim() : "";
  const end = typeof endDate === "string" ? endDate.trim() : "";

  if (!start && !end) {
    return { valid: true, startDate: "", endDate: "" };
  }
  if ((start && !end) || (!start && end)) {
    return { valid: false, error: "Vui lòng chọn đầy đủ cả Từ ngày và Đến ngày." };
  }
  if (start > end) {
    return { valid: false, error: "Ngày bắt đầu phải nhỏ hơn hoặc bằng ngày kết thúc." };
  }
  return { valid: true, startDate: start, endDate: end };
}

export function buildAnalyticsTimeParams(options = {}) {
  const startInput = options.start_date ?? options.startDate ?? "";
  const endInput = options.end_date ?? options.endDate ?? "";
  const validation = validateDateRange(startInput, endInput);
  if (!validation.valid) {
    return { valid: false, error: validation.error, params: null };
  }
  if (validation.startDate && validation.endDate) {
    return {
      valid: true,
      params: { start_date: validation.startDate, end_date: validation.endDate },
      cacheSuffix: `${validation.startDate}_${validation.endDate}`,
    };
  }
  const parsedDays = Number(options.days ?? 7);
  const days = Number.isFinite(parsedDays) && parsedDays > 0 ? parsedDays : 7;
  return {
    valid: true,
    params: { days },
    cacheSuffix: `days_${days}`,
  };
}

export function normalizeSensorStat(sensorType, stat) {
  const fallback = FALLBACK_SENSORS.find((s) => s.sensor_type === sensorType);
  if (!stat || typeof stat !== "object") {
    return {
      sensor_type: sensorType,
      label: fallback?.label || sensorType,
      unit: fallback?.unit || "",
      scope: fallback?.scope || "zone",
      min: null,
      max: null,
      avg: null,
      p95: null,
      completeness: null,
      pct_in_range: null,
      count: null,
    };
  }
  return {
    sensor_type: sensorType,
    label: stat.label || fallback?.label || sensorType,
    unit: stat.unit ?? fallback?.unit ?? "",
    scope: stat.scope || fallback?.scope || "zone",
    min: stat.min ?? null,
    max: stat.max ?? null,
    avg: stat.avg ?? null,
    p95: stat.p95 ?? null,
    completeness: stat.completeness ?? null,
    pct_in_range: stat.pct_in_range ?? null,
    count: stat.count ?? null,
  };
}

export function normalizeHistoricalAnalysis(raw) {
  if (!raw || typeof raw !== "object") return null;
  const rawStats = raw.sensor_stats && typeof raw.sensor_stats === "object" ? raw.sensor_stats : {};
  const sensorStats = {};
  for (const [key, value] of Object.entries(rawStats)) {
    sensorStats[key] = normalizeSensorStat(key, value);
  }
  return {
    greenhouse_id: raw.greenhouse_id ?? null,
    zone_id: raw.zone_id ?? null,
    period: raw.period ?? null,
    from_day: raw.from_day ?? null,
    to_day: raw.to_day ?? null,
    has_data: raw.has_data !== undefined ? Boolean(raw.has_data) : Object.keys(sensorStats).length > 0,
    message: raw.message ?? "",
    sensor_stats: sensorStats,
    daily_series: Array.isArray(raw.daily_series) ? raw.daily_series : [],
    alerts_summary: raw.alerts_summary ?? null,
    irrigation_events: raw.irrigation_events ?? null,
    total_irrigation_minutes: raw.total_irrigation_minutes ?? null,
    estimated_water_liters: raw.estimated_water_liters ?? null,
    average_irrigation_duration: raw.average_irrigation_duration ?? null,
    soil_moisture_improvement: raw.soil_moisture_improvement ?? null,
  };
}

export function normalizeCorrelationAnalysis(raw) {
  if (!raw || typeof raw !== "object") return null;
  const correlations = Array.isArray(raw.correlations)
    ? raw.correlations.map((item) => {
        const fallback = FALLBACK_SENSORS.find((s) => s.sensor_type === item.sensor_type);
        return {
          sensor_type: item.sensor_type,
          label: item.label || fallback?.label || item.sensor_type,
          unit: item.unit ?? fallback?.unit ?? "",
          scope: item.scope || fallback?.scope || "zone",
          r: item.r ?? null,
          n_pairs: item.n_pairs ?? null,
        };
      })
    : [];

  const targetFallback = FALLBACK_SENSORS.find((s) => s.sensor_type === raw.target_sensor);
  return {
    greenhouse_id: raw.greenhouse_id ?? null,
    zone_id: raw.zone_id ?? null,
    target_sensor: raw.target_sensor ?? null,
    target_label: raw.target_label || targetFallback?.label || raw.target_sensor || "",
    period: raw.period ?? null,
    has_data: raw.has_data !== undefined ? Boolean(raw.has_data) : correlations.some((c) => c.r !== null),
    sample_buckets: raw.sample_buckets ?? null,
    correlations,
    matrix: raw.matrix ?? null,
    explanation: raw.explanation ?? "",
  };
}

export function normalizeForecastAnalysis(raw) {
  if (!raw || typeof raw !== "object") return null;
  const fallback = FALLBACK_SENSORS.find((s) => s.sensor_type === raw.sensor_type);
  const thresholds = raw.thresholds && typeof raw.thresholds === "object"
    ? {
        normal_min: raw.thresholds.normal_min ?? null,
        normal_max: raw.thresholds.normal_max ?? null,
        critical_below: raw.thresholds.critical_below ?? null,
        critical_above: raw.thresholds.critical_above ?? null,
      }
    : { normal_min: null, normal_max: null, critical_below: null, critical_above: null };

  const observedPoints = Array.isArray(raw.observed_points)
    ? raw.observed_points.map((p) => ({ timestamp: p.timestamp, value: p.value ?? null }))
    : [];
  const forecastPoints = Array.isArray(raw.forecast_points)
    ? raw.forecast_points.map((p) => ({
        timestamp: p.timestamp,
        value: p.value ?? null,
        lower: p.lower ?? null,
        upper: p.upper ?? null,
      }))
    : [];

  return {
    greenhouse_id: raw.greenhouse_id ?? null,
    zone_id: raw.zone_id ?? null,
    sensor_type: raw.sensor_type ?? null,
    label: raw.label || fallback?.label || raw.sensor_type || "",
    unit: raw.unit ?? fallback?.unit ?? "",
    scope: raw.scope || fallback?.scope || "zone",
    has_data: raw.has_data !== undefined
      ? Boolean(raw.has_data)
      : observedPoints.length > 0 || forecastPoints.length > 0,
    current_value: raw.current_value ?? null,
    thresholds,
    trend_per_hour: raw.trend_per_hour ?? null,
    hours_until_warning: raw.hours_until_warning ?? null,
    hours_until_critical: raw.hours_until_critical ?? null,
    observed_points: observedPoints,
    forecast_points: forecastPoints,
    explanation: raw.explanation ?? "",
  };
}

export class AIAnalyticsService {
  constructor({
    apiClient = api,
    endpoints = API_ENDPOINTS.AI,
    bigdataEndpoints = API_ENDPOINTS.CORE_OPERATIONS.BIGDATA,
  } = {}) {
    this.apiClient = apiClient;
    this.endpoints = endpoints;
    this.bigdataEndpoints = bigdataEndpoints;
    this.cache = new Map();
    this.cacheConfig = {
      historicalAnalysis: { ttl: 300000, key: "ai_analytics_hist" },
      correlationAnalysis: { ttl: 300000, key: "ai_analytics_corr" },
      forecastAnalysis: { ttl: 120000, key: "ai_analytics_fcst" },
      optimizationRecs: { ttl: 3600000, key: "ai_analytics_opt" },
      modelPerformance: { ttl: 7200000, key: "ai_analytics_model_perf" },
    };
  }

  _isCacheValid(key, ttl) {
    const cached = this.cache.get(key);
    if (!cached) return false;
    return (Date.now() - (cached.timestamp || 0)) < ttl;
  }

  _setCache(key, data) {
    this.cache.set(key, { data, timestamp: Date.now() });
  }

  _getCache(key) {
    return this.cache.get(key)?.data ?? null;
  }

  _clearCache(key) {
    this.cache.delete(key);
  }

  async getCatalog(options = {}) {
    try {
      const data = await fetchCatalogWithFallback(
        this.apiClient,
        this.endpoints,
        this.bigdataEndpoints,
        options.signal
      );
      return { success: true, data };
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: normalizeCatalogPayload(null) };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: normalizeCatalogPayload(null),
      };
    }
  }

  async getZones(options = {}) {
    try {
      const data = await fetchZonesWithFallback(
        this.apiClient,
        this.endpoints,
        this.bigdataEndpoints,
        options.signal
      );
      return { success: true, data };
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: normalizeZonesPayload(null) };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: normalizeZonesPayload(null),
      };
    }
  }

  async getHistoricalAnalysis(options = {}) {
    const { forceRefresh = false, signal } = options;
    const gh = normalizeGreenhouseId(options.gh ?? options.greenhouseId ?? options.greenhouse_id);
    const zone = normalizeZoneId(options.zone ?? options.zoneId ?? options.zone_id);
    const timeQuery = buildAnalyticsTimeParams(options);

    if (!timeQuery.valid) {
      return { success: false, error: timeQuery.error, data: null };
    }

    const cacheKey = `${this.cacheConfig.historicalAnalysis.key}_${gh}_${zone}_${timeQuery.cacheSuffix}`;
    if (!forceRefresh && this._isCacheValid(cacheKey, this.cacheConfig.historicalAnalysis.ttl)) {
      const cachedData = this._getCache(cacheKey);
      if (cachedData) {
        return { success: true, data: cachedData };
      }
    }

    try {
      const response = await this.apiClient.get(this.endpoints.ANALYTICS_HISTORY, {
        params: { gh, zone, ...timeQuery.params },
        signal,
      });
      const normalized = normalizeHistoricalAnalysis(response.data);
      if (!normalized) {
        throw new Error("Dữ liệu phân tích lịch sử không hợp lệ.");
      }
      let analysisText = `Phân tích lịch sử cho giai đoạn ${normalized.period || `${gh}/${zone}`}.`;
      if (normalized.message) {
        analysisText += `\nLưu ý: ${normalized.message}`;
      }
      const resultData = { ...normalized, derivedText: analysisText };
      this._setCache(cacheKey, resultData);
      return { success: true, data: resultData };
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: null };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: this._getCache(cacheKey),
      };
    }
  }

  async getCorrelationAnalysis(options = {}) {
    const { forceRefresh = false, signal } = options;
    const gh = normalizeGreenhouseId(options.gh ?? options.greenhouseId ?? options.greenhouse_id);
    const zone = normalizeZoneId(options.zone ?? options.zoneId ?? options.zone_id);
    const targetSensor = String(options.target_sensor ?? options.targetSensor ?? options.sensorType ?? "soil_moisture").trim() || "soil_moisture";
    const timeQuery = buildAnalyticsTimeParams(options);

    if (!timeQuery.valid) {
      return { success: false, error: timeQuery.error, data: null };
    }

    const cacheKey = `${this.cacheConfig.correlationAnalysis.key}_${gh}_${zone}_${targetSensor}_${timeQuery.cacheSuffix}`;
    if (!forceRefresh && this._isCacheValid(cacheKey, this.cacheConfig.correlationAnalysis.ttl)) {
      const cachedData = this._getCache(cacheKey);
      if (cachedData) {
        return { success: true, data: cachedData };
      }
    }

    try {
      const response = await this.apiClient.get(this.endpoints.ANALYTICS_CORRELATION, {
        params: { gh, zone, target_sensor: targetSensor, ...timeQuery.params },
        signal,
      });
      const normalized = normalizeCorrelationAnalysis(response.data);
      if (!normalized) {
        throw new Error("Dữ liệu tương quan cảm biến không hợp lệ.");
      }
      this._setCache(cacheKey, normalized);
      return { success: true, data: normalized };
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: null };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: this._getCache(cacheKey),
      };
    }
  }

  async getForecastAnalysis(options = {}) {
    const { forceRefresh = false, signal } = options;
    const gh = normalizeGreenhouseId(options.gh ?? options.greenhouseId ?? options.greenhouse_id);
    const zone = normalizeZoneId(options.zone ?? options.zoneId ?? options.zone_id);
    const sensorType = String(options.sensor_type ?? options.sensorType ?? "soil_moisture").trim() || "soil_moisture";
    const parsedHorizon = Number(options.horizon_minutes ?? options.horizonMinutes ?? 180);
    const parsedLookback = Number(options.lookback_hours ?? options.lookbackHours ?? 6);
    const horizonMinutes = Number.isFinite(parsedHorizon) && parsedHorizon > 0 ? parsedHorizon : 180;
    const lookbackHours = Number.isFinite(parsedLookback) && parsedLookback > 0 ? parsedLookback : 6;

    const cacheKey = `${this.cacheConfig.forecastAnalysis.key}_${gh}_${zone}_${sensorType}_${horizonMinutes}_${lookbackHours}`;
    if (!forceRefresh && this._isCacheValid(cacheKey, this.cacheConfig.forecastAnalysis.ttl)) {
      const cachedData = this._getCache(cacheKey);
      if (cachedData) {
        return { success: true, data: cachedData };
      }
    }

    try {
      const response = await this.apiClient.get(this.endpoints.ANALYTICS_FORECAST, {
        params: {
          gh,
          zone,
          sensor_type: sensorType,
          horizon_minutes: horizonMinutes,
          lookback_hours: lookbackHours,
        },
        signal,
      });
      const normalized = normalizeForecastAnalysis(response.data);
      if (!normalized) {
        throw new Error("Dữ liệu dự báo xu hướng không hợp lệ.");
      }
      this._setCache(cacheKey, normalized);
      return { success: true, data: normalized };
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: null };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: this._getCache(cacheKey),
      };
    }
  }

  async getAnalyticsChartData(type, options = {}) {
    if (type === "prediction" || type === "forecast") {
      const res = await this.getForecastAnalysis(options);
      if (!res.success) {
        return {
          success: false,
          canceled: res.canceled,
          error: res.error,
          data: { chart: { labels: [], values: [] }, text: "", raw: res.data },
        };
      }
      const points = res.data.forecast_points || [];
      return {
        success: true,
        data: {
          chart: {
            labels: points.map((p) => p.timestamp),
            values: points.map((p) => p.value),
          },
          text: res.data.explanation || "Không có diễn giải dự báo.",
          raw: res.data,
        },
      };
    }

    if (type === "correlation") {
      const res = await this.getCorrelationAnalysis(options);
      if (!res.success) {
        return {
          success: false,
          canceled: res.canceled,
          error: res.error,
          data: { chart: { labels: [], values: [] }, text: "", raw: res.data },
        };
      }
      const items = res.data.correlations || [];
      return {
        success: true,
        data: {
          chart: {
            labels: items.map((c) => c.label || c.sensor_type),
            values: items.map((c) => c.r),
          },
          text: res.data.explanation || "Không có diễn giải tương quan.",
          raw: res.data,
        },
      };
    }

    if (type === "overview" || type === "history") {
      const res = await this.getHistoricalAnalysis(options);
      if (!res.success) {
        return {
          success: false,
          canceled: res.canceled,
          error: res.error,
          data: { chart: { labels: [], values: [] }, text: "", raw: res.data },
        };
      }
      const stats = res.data.sensor_stats || {};
      return {
        success: true,
        data: {
          chart: {
            labels: Object.values(stats).map((s) => s.label),
            values: Object.values(stats).map((s) => s.avg),
          },
          text: res.data.derivedText || res.data.message || "",
          raw: res.data,
        },
      };
    }

    return {
      success: false,
      error: "Loại phân tích không hợp lệ.",
      data: { chart: { labels: [], values: [] }, text: "" },
    };
  }

  async getGeneralOptimizationRecommendations(options = {}) {
    const { forceRefresh = false, signal } = options;
    const gh = normalizeGreenhouseId(options.gh ?? options.greenhouseId ?? options.greenhouse_id);
    const zone = normalizeZoneId(options.zone ?? options.zoneId ?? options.zone_id);
    const parsedDays = Number(options.days ?? 14);
    const days = Number.isFinite(parsedDays) && parsedDays > 0 ? parsedDays : 14;
    const cacheKey = `${this.cacheConfig.optimizationRecs.key}_${gh}_${zone}_${days}`;

    if (!forceRefresh && this._isCacheValid(cacheKey, this.cacheConfig.optimizationRecs.ttl)) {
      const cached = this._getCache(cacheKey);
      if (cached) return { success: true, data: cached };
    }

    try {
      const response = await this.apiClient.get(this.endpoints.ANALYTICS_OPTIMIZE, {
        params: { gh, zone, days },
        signal,
      });
      if (response.data) {
        this._setCache(cacheKey, response.data);
        return { success: true, data: response.data };
      }
      throw new Error("Dữ liệu tối ưu hóa không hợp lệ.");
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: null };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: this._getCache(cacheKey),
      };
    }
  }

  async getModelPerformance(options = {}) {
    const { forceRefresh = false, signal } = options;
    const cacheKey = this.cacheConfig.modelPerformance.key;

    if (!forceRefresh && this._isCacheValid(cacheKey, this.cacheConfig.modelPerformance.ttl)) {
      const cached = this._getCache(cacheKey);
      if (cached) return { success: true, data: cached };
    }

    try {
      const response = await this.apiClient.get(this.endpoints.ANALYTICS_MODEL_PERFORMANCE, {
        signal,
      });
      if (response.data) {
        this._setCache(cacheKey, response.data);
        return { success: true, data: response.data };
      }
      throw new Error("Dữ liệu hiệu suất mô hình AI không hợp lệ.");
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: null };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: this._getCache(cacheKey),
      };
    }
  }
}

const aiAnalyticsService = new AIAnalyticsService();
export default aiAnalyticsService;
