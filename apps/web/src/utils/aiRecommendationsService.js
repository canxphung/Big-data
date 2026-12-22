// utils/aiRecommendationsService.js
import api from "./api";
import { API_ENDPOINTS, ERROR_MESSAGES, HTTP_STATUS } from "./constants";
import {
  fetchCatalogWithFallback,
  fetchZonesWithFallback,
  isAbortError,
  normalizeCatalogPayload,
  normalizeGreenhouseId,
  normalizeZoneId,
  normalizeZonesPayload,
} from "./aiChatService";

export function normalizeRecommendationPayload(raw) {
  if (!raw || typeof raw !== "object") return null;
  const zones = Array.isArray(raw.zones)
    ? raw.zones.map((z) => ({
        greenhouse_id: z.greenhouse_id ?? raw.greenhouse_id ?? null,
        zone_id: z.zone_id ?? null,
        name: z.name ?? z.zone_id ?? null,
        plant_types: Array.isArray(z.plant_types) ? z.plant_types : [],
        should_irrigate: Boolean(z.should_irrigate),
        duration_minutes: z.duration_minutes ?? null,
        recommended_water_liters: z.recommended_water_liters ?? null,
        soil_moisture: z.soil_moisture ?? null,
        status_summary: z.status_summary ?? null,
        irrigation_time: z.irrigation_time ?? null,
        reason: z.reason ?? "",
      }))
    : [];

  return {
    id: raw.id ?? null,
    timestamp: raw.timestamp ?? null,
    greenhouse_id: raw.greenhouse_id ?? null,
    zone_id: raw.zone_id ?? null,
    plant_types: Array.isArray(raw.plant_types) ? raw.plant_types : [],
    should_irrigate: Boolean(raw.should_irrigate),
    blocked_reason: raw.blocked_reason ?? null,
    confidence: raw.confidence ?? null,
    duration_minutes: raw.duration_minutes ?? null,
    irrigation_time: raw.irrigation_time ?? null,
    irrigation_datetime: raw.irrigation_datetime ?? null,
    soil_moisture: raw.soil_moisture ?? null,
    water_level: raw.water_level ?? null,
    sensor_snapshot: raw.sensor_snapshot ?? null,
    advisories: Array.isArray(raw.advisories) ? raw.advisories : [],
    zones,
    reason: raw.reason ?? "",
    water_savings: raw.water_savings ?? null,
    status: raw.status ?? "created",
    sent_to_core: Boolean(raw.sent_to_core),
    core_command_id: raw.core_command_id ?? null,
  };
}

export function normalizeHistoryItem(item) {
  const rec = item?.recommendation && typeof item.recommendation === "object"
    ? item.recommendation
    : {};
  const greenhouseId = item?.greenhouse_id ?? rec.greenhouse_id ?? null;
  const zoneId = item?.zone_id ?? rec.zone_id ?? null;
  const blockedReason = rec.blocked_reason ?? item?.blocked_reason ?? null;
  const sentToCore = Boolean(item?.sent_to_core);
  const status = item?.status ?? "created";
  const parsedDate = item?.timestamp ? new Date(item.timestamp) : null;
  const displayTimestamp = parsedDate && !Number.isNaN(parsedDate.getTime())
    ? parsedDate.toLocaleString("vi-VN")
    : "—";

  const isActionable = Boolean(
    item?.id
    && !sentToCore
    && !blockedReason
    && rec.should_irrigate !== false
    && ["created", "pending", "pending_approval"].includes(status)
  );

  return {
    ...item,
    greenhouse_id: greenhouseId,
    zone_id: zoneId,
    sent_to_core: sentToCore,
    core_command_id: item?.core_command_id ?? null,
    water_savings: item?.water_savings ?? rec.water_savings ?? null,
    recommendation: {
      ...rec,
      blocked_reason: blockedReason,
      advisories: Array.isArray(rec.advisories) ? rec.advisories : [],
      zones: Array.isArray(rec.zones) ? rec.zones : [],
    },
    displayTimestamp,
    isActionable,
  };
}

export function buildCreateRecommendationPayload(input = {}) {
  const greenhouseId = normalizeGreenhouseId(input.greenhouse_id ?? input.greenhouseId ?? input.gh);
  const zoneId = normalizeZoneId(input.zone_id ?? input.zoneId ?? input.zone, "all", { allowAll: true });
  const rawPlants = input.plant_types ?? input.plantTypes;
  const plantTypes = Array.isArray(rawPlants) && rawPlants.length > 0
    ? rawPlants.map((p) => String(p).trim()).filter(Boolean)
    : ["tomato"];
  const priority = input.priority === "high" ? "high" : "normal";
  const autoSend = Boolean(input.auto_send ?? input.autoSend ?? false);

  return {
    greenhouse_id: greenhouseId,
    zone_id: zoneId,
    plant_types: plantTypes.length > 0 ? plantTypes : ["tomato"],
    priority,
    auto_send: autoSend,
  };
}

export function buildHistoryQueryParams(options = {}) {
  const days = Number(options.days) > 0 ? Number(options.days) : 14;
  const limit = Number(options.limit) > 0 ? Number(options.limit) : 20;
  const gh = typeof (options.gh ?? options.greenhouseId) === "string"
    ? (options.gh ?? options.greenhouseId).trim().toLowerCase()
    : "";
  const zone = typeof (options.zone ?? options.zoneId) === "string"
    ? (options.zone ?? options.zoneId).trim().toLowerCase()
    : "";

  const params = { days, limit };
  if (gh && gh !== "all") params.gh = gh;
  if (zone && zone !== "all") params.zone = zone;
  return params;
}

export function buildOptimizeScheduleParams(options = {}) {
  const gh = normalizeGreenhouseId(options.gh ?? options.greenhouseId ?? options.greenhouse_id);
  const zone = normalizeZoneId(options.zone ?? options.zoneId ?? options.zone_id);
  const plantType = String(options.plant_type ?? options.plantType ?? "tomato").trim() || "tomato";
  const parsedDays = Number(options.days ?? options.analysis_period_days ?? 14);
  const days = Number.isFinite(parsedDays) && parsedDays > 0 ? parsedDays : 14;
  return { gh, zone, plant_type: plantType, days };
}

export class AIRecommendationsService {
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
      recommendationHistory: { ttl: 120000, key: "ai_rec_history" },
      optimizedSchedule: { ttl: 3600000, key: "ai_opt_schedule" },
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

  _clearCacheByPrefix(prefix) {
    for (const key of this.cache.keys()) {
      if (key.startsWith(prefix)) {
        this.cache.delete(key);
      }
    }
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

  async createRecommendation(input = {}, options = {}) {
    const payload = buildCreateRecommendationPayload(input);
    try {
      const response = await this.apiClient.post(this.endpoints.RECOMMENDATION_CREATE, payload, {
        signal: options.signal,
      });
      const normalized = normalizeRecommendationPayload(response.data);
      if (!normalized) {
        throw new Error("Dữ liệu khuyến nghị trả về không hợp lệ.");
      }
      this._clearCacheByPrefix(this.cacheConfig.recommendationHistory.key);
      return { success: true, data: normalized };
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: null };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: null,
      };
    }
  }

  async getRecommendationHistory(options = {}) {
    const { forceRefresh = false, signal } = options;
    const params = buildHistoryQueryParams(options);
    const cacheKey = `${this.cacheConfig.recommendationHistory.key}_${params.gh || "all"}_${params.zone || "all"}_${params.days}_${params.limit}`;

    if (!forceRefresh && this._isCacheValid(cacheKey, this.cacheConfig.recommendationHistory.ttl)) {
      const cachedData = this._getCache(cacheKey);
      if (cachedData) {
        return { success: true, data: cachedData };
      }
    }

    try {
      const response = await this.apiClient.get(this.endpoints.RECOMMENDATION_HISTORY, {
        params,
        signal,
      });
      if (!Array.isArray(response.data)) {
        throw new Error("Dữ liệu lịch sử khuyến nghị không đúng định dạng.");
      }
      const processedHistory = response.data.map(normalizeHistoryItem);
      this._setCache(cacheKey, processedHistory);
      return { success: true, data: processedHistory };
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: [] };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: this._getCache(cacheKey) || [],
      };
    }
  }

  async getRecommendationById(recommendationId, options = {}) {
    if (!recommendationId) {
      return { success: false, error: "Thiếu mã khuyến nghị.", data: null };
    }
    try {
      const response = await this.apiClient.get(this.endpoints.RECOMMENDATION_BY_ID(recommendationId), {
        signal: options.signal,
      });
      return { success: true, data: normalizeRecommendationPayload(response.data) };
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: null };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: null,
      };
    }
  }

  async getOptimizedSchedule(options = {}) {
    const { forceRefresh = false, signal } = options;
    const params = buildOptimizeScheduleParams(options);
    const cacheKey = `${this.cacheConfig.optimizedSchedule.key}_${params.gh}_${params.zone}_${params.plant_type}_${params.days}`;

    if (!forceRefresh && this._isCacheValid(cacheKey, this.cacheConfig.optimizedSchedule.ttl)) {
      const cachedData = this._getCache(cacheKey);
      if (cachedData) {
        return { success: true, data: cachedData };
      }
    }

    try {
      const response = await this.apiClient.get(this.endpoints.RECOMMENDATION_OPTIMIZE_SCHEDULE, {
        params,
        signal,
      });
      if (response.data && Array.isArray(response.data.schedule)) {
        const normalized = {
          greenhouse_id: response.data.greenhouse_id || params.gh,
          zone_id: response.data.zone_id || params.zone,
          plant_type: response.data.plant_type || params.plant_type,
          analysis_period_days: response.data.analysis_period_days ?? params.days,
          data_points_analyzed: response.data.data_points_analyzed ?? null,
          schedule: response.data.schedule,
          recommendation: response.data.recommendation ?? "",
        };
        this._setCache(cacheKey, normalized);
        return { success: true, data: normalized };
      }
      throw new Error("Dữ liệu lịch tưới tối ưu không đúng định dạng.");
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: null };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: this._getCache(cacheKey) || null,
      };
    }
  }

  async sendRecommendationToCore(recommendationId, options = {}) {
    if (!recommendationId) {
      return { success: false, error: "Thiếu mã khuyến nghị." };
    }
    const priority = options.priority === "high" ? "high" : "normal";

    try {
      const response = await this.apiClient.post(
        this.endpoints.RECOMMENDATION_SEND_TO_CORE(recommendationId),
        {},
        { params: { priority }, signal: options.signal }
      );
      const data = response.data || {};
      if (data.success !== false) {
        this._clearCacheByPrefix(this.cacheConfig.recommendationHistory.key);
        return { success: true, data };
      }
      return {
        success: false,
        error: data.message || "Gửi lệnh tới Core Operations thất bại.",
      };
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true };
      const isForbidden = error?.status === HTTP_STATUS.FORBIDDEN;
      return {
        success: false,
        forbidden: isForbidden,
        error: isForbidden
          ? "Bạn không có quyền gửi lệnh tới Core Operations (yêu cầu vai trò Admin hoặc Manager)."
          : (error.message || ERROR_MESSAGES.SERVER_ERROR),
      };
    }
  }

  async applyOptimizedScheduleToCore() {
    return {
      success: false,
      message: "Chức năng áp dụng lịch tối ưu tự động chưa được hỗ trợ qua giao diện này.",
    };
  }
}

const aiRecommendationsService = new AIRecommendationsService();
export default aiRecommendationsService;
