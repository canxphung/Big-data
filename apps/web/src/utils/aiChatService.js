// utils/aiChatService.js
import axios from "axios";
import api from "./api";
import { API_ENDPOINTS, ERROR_MESSAGES, HTTP_STATUS } from "./constants";

export const DEFAULT_GREENHOUSE_ID = "gh01";
export const DEFAULT_ZONE_ID = "z1";

export const DEFAULT_GREENHOUSES = ["gh01", "gh02", "gh03"].map((greenhouse_id) => ({
  greenhouse_id,
  water_level: null,
  zones: ["z1", "z2", "z3", "z4"].map((zone_id) => ({
    zone_id,
    last_seen: null,
    is_stale: false,
    pump_state: null,
    pump_mode: null,
  })),
}));

export const FALLBACK_SENSORS = [
  { sensor_type: "temperature", label: "Nhiệt độ không khí", unit: "°C", scope: "zone" },
  { sensor_type: "humidity", label: "Độ ẩm không khí", unit: "%", scope: "zone" },
  { sensor_type: "light", label: "Cường độ ánh sáng", unit: "lux", scope: "zone" },
  { sensor_type: "soil_moisture", label: "Độ ẩm đất", unit: "%", scope: "zone" },
  { sensor_type: "co2", label: "Nồng độ CO2", unit: "ppm", scope: "zone" },
  { sensor_type: "soil_temperature", label: "Nhiệt độ đất", unit: "°C", scope: "zone" },
  { sensor_type: "soil_ph", label: "Độ pH đất", unit: "pH", scope: "zone" },
  { sensor_type: "soil_ec", label: "Độ dẫn điện đất", unit: "mS/cm", scope: "zone" },
  { sensor_type: "water_level", label: "Mực nước bồn chứa", unit: "%", scope: "greenhouse" },
  { sensor_type: "water_flow", label: "Lưu lượng nước tưới", unit: "L/min", scope: "zone" },
];

export const DEFAULT_PLANT_PROFILES = {
  tomato: { label: "Cà chua" },
  cucumber: { label: "Dưa chuột" },
  lettuce: { label: "Xà lách" },
  pepper: { label: "Ớt chuông" },
  strawberry: { label: "Dâu tây" },
  default: { label: "Mặc định" },
};

export function isAbortError(error) {
  if (!error) return false;
  if (typeof axios?.isCancel === "function" && axios.isCancel(error)) return true;
  return error.name === "CanceledError" || error.name === "AbortError" || error.code === "ERR_CANCELED";
}

export function normalizeGreenhouseId(gh, fallback = DEFAULT_GREENHOUSE_ID) {
  if (typeof gh !== "string") return fallback;
  const trimmed = gh.trim().toLowerCase();
  return trimmed || fallback;
}

export function normalizeZoneId(zone, fallback = DEFAULT_ZONE_ID, { allowAll = false } = {}) {
  if (typeof zone !== "string") return fallback;
  const trimmed = zone.trim().toLowerCase();
  if (!trimmed) return fallback;
  if (allowAll && trimmed === "all") return "all";
  return trimmed;
}

export function normalizeCatalogPayload(raw) {
  const sensors = Array.isArray(raw?.sensors) && raw.sensors.length > 0
    ? raw.sensors.map((s) => {
        const fallback = FALLBACK_SENSORS.find((f) => f.sensor_type === s.sensor_type);
        return {
          ...fallback,
          ...s,
          label: s.label || fallback?.label || s.sensor_type,
          unit: s.unit ?? fallback?.unit ?? "",
          scope: s.scope || fallback?.scope || "zone",
        };
      })
    : FALLBACK_SENSORS;

  const rawProfiles = raw?.plant_profiles && typeof raw.plant_profiles === "object"
    ? raw.plant_profiles
    : {};
  const plantProfiles = {};
  const keys = new Set([...Object.keys(DEFAULT_PLANT_PROFILES), ...Object.keys(rawProfiles)]);
  for (const key of keys) {
    const rawEntry = rawProfiles[key];
    const defaultEntry = DEFAULT_PLANT_PROFILES[key];
    const rawLabel = typeof rawEntry === "string" ? rawEntry : rawEntry?.name_vi || rawEntry?.label || rawEntry?.name;
    plantProfiles[key] = {
      ...(typeof rawEntry === "object" && rawEntry !== null ? rawEntry : {}),
      label: defaultEntry?.label || rawLabel || key,
    };
  }

  return {
    catalog_version: raw?.catalog_version ?? null,
    topology: raw?.topology || { greenhouses: 3, zones_per_greenhouse: 4, timezone: "Asia/Ho_Chi_Minh" },
    sensors,
    plant_profiles: plantProfiles,
  };
}

export function buildSensorOptions(catalog) {
  const list = Array.isArray(catalog?.sensors) && catalog.sensors.length > 0
    ? catalog.sensors
    : FALLBACK_SENSORS;
  return list.map((s) => ({
    ...s,
    optionLabel: s.scope === "greenhouse" ? `${s.label} (Cả nhà kính)` : s.label,
  }));
}

export function buildPlantProfileOptions(catalog) {
  const profiles = catalog?.plant_profiles || DEFAULT_PLANT_PROFILES;
  return Object.entries(profiles).map(([key, profile]) => ({
    value: key,
    label: DEFAULT_PLANT_PROFILES[key]?.label || profile?.name_vi || profile?.label || profile?.name || key,
  }));
}

export function normalizeZonesPayload(raw) {
  const greenhouses = Array.isArray(raw?.greenhouses) && raw.greenhouses.length > 0
    ? raw.greenhouses.map((g) => ({
        greenhouse_id: normalizeGreenhouseId(g.greenhouse_id),
        water_level: g.water_level ?? null,
        zones: Array.isArray(g.zones)
          ? g.zones.map((z) => ({
              zone_id: normalizeZoneId(z.zone_id),
              last_seen: z.last_seen ?? null,
              is_stale: Boolean(z.is_stale),
              pump_state: z.pump_state ?? null,
              pump_mode: z.pump_mode ?? null,
            }))
          : [],
      }))
    : DEFAULT_GREENHOUSES;

  return {
    greenhouses,
    stale_after_s: raw?.stale_after_s ?? null,
    server_time: raw?.server_time ?? null,
  };
}

export async function fetchCatalogWithFallback(
  apiClient = api,
  aiEndpoints = API_ENDPOINTS.AI,
  bigdataEndpoints = API_ENDPOINTS.CORE_OPERATIONS.BIGDATA,
  signal
) {
  try {
    const res = await apiClient.get(aiEndpoints.CATALOG, { signal });
    return normalizeCatalogPayload(res.data);
  } catch (error) {
    if (isAbortError(error)) throw error;
    if (bigdataEndpoints?.CATALOG) {
      const fallbackRes = await apiClient.get(bigdataEndpoints.CATALOG, { signal });
      return normalizeCatalogPayload(fallbackRes.data);
    }
    throw error;
  }
}

export async function fetchZonesWithFallback(
  apiClient = api,
  aiEndpoints = API_ENDPOINTS.AI,
  bigdataEndpoints = API_ENDPOINTS.CORE_OPERATIONS.BIGDATA,
  signal
) {
  try {
    const res = await apiClient.get(aiEndpoints.ZONES, { signal });
    return normalizeZonesPayload(res.data);
  } catch (error) {
    if (isAbortError(error)) throw error;
    if (bigdataEndpoints?.ZONES) {
      const fallbackRes = await apiClient.get(bigdataEndpoints.ZONES, { signal });
      return normalizeZonesPayload(fallbackRes.data);
    }
    throw error;
  }
}

let sessionCounter = 0;

export class AIChatService {
  constructor({
    apiClient = api,
    endpoints = API_ENDPOINTS.AI,
    bigdataEndpoints = API_ENDPOINTS.CORE_OPERATIONS.BIGDATA,
  } = {}) {
    this.apiClient = apiClient;
    this.endpoints = endpoints;
    this.bigdataEndpoints = bigdataEndpoints;
    this.conversationHistory = [];
    this.sessionId = this.generateSessionId();
  }

  generateSessionId() {
    sessionCounter += 1;
    return `chat_${Date.now()}_${sessionCounter}`;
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

  async getCurrentSensors(options = {}) {
    const gh = normalizeGreenhouseId(options.gh ?? options.greenhouseId ?? options.greenhouse_id);
    const zone = normalizeZoneId(options.zone ?? options.zoneId ?? options.zone_id);
    try {
      const response = await this.apiClient.get(this.endpoints.SENSORS_CURRENT, {
        params: { gh, zone },
        signal: options.signal,
      });
      const data = response.data || {};
      return {
        success: true,
        data: {
          greenhouse_id: data.greenhouse_id || gh,
          zone_id: data.zone_id || zone,
          readings: data.readings || {},
          pump: data.pump || null,
          active_alerts: Array.isArray(data.active_alerts) ? data.active_alerts : [],
          flat_values: data.flat_values || {},
          timestamp: data.timestamp ?? null,
        },
      };
    } catch (error) {
      if (isAbortError(error)) return { success: false, canceled: true, data: null };
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        data: null,
      };
    }
  }

  async sendMessage(message, options = {}) {
    const trimmed = typeof message === "string" ? message.trim() : "";
    if (!trimmed) {
      return {
        success: false,
        error: "Vui lòng nhập nội dung câu hỏi.",
        response: this.generateFallbackResponse("", { message: "Vui lòng nhập nội dung câu hỏi." }),
      };
    }

    const greenhouseId = normalizeGreenhouseId(options.greenhouseId ?? options.greenhouse_id ?? options.gh);
    const zoneId = normalizeZoneId(options.zoneId ?? options.zone_id ?? options.zone);
    const userId = options.userId ?? options.user_id ?? null;
    const startTime = Date.now();

    const payload = {
      text: trimmed,
      greenhouse_id: greenhouseId,
      zone_id: zoneId,
      user_id: userId,
      timestamp: new Date().toISOString(),
    };

    try {
      const response = await this.apiClient.post(this.endpoints.CHAT_MESSAGE, payload, {
        signal: options.signal,
      });
      const aiData = response.data || {};
      const actionsTaken = Array.isArray(aiData.actions_taken) ? aiData.actions_taken : [];
      const advisories = Array.isArray(aiData.advisories) ? aiData.advisories : [];

      const normalizedResponse = {
        text: aiData.text ?? "",
        intent: aiData.intent || "unknown",
        greenhouse_id: aiData.greenhouse_id || greenhouseId,
        zone_id: aiData.zone_id || zoneId,
        entities: aiData.entities || {},
        sensor_context: aiData.sensor_context || null,
        advisories,
        recommendation_id: aiData.recommendation_id ?? null,
        actions_taken: actionsTaken,
        actions_taken_by_ai: actionsTaken,
        source: aiData.source || "local",
        timestamp: aiData.timestamp || new Date().toISOString(),
      };

      this.updateConversationHistory(trimmed, normalizedResponse);

      return {
        success: true,
        response: normalizedResponse,
        processingTime: Date.now() - startTime,
      };
    } catch (error) {
      if (isAbortError(error)) {
        return { success: false, canceled: true };
      }
      const fallback = this.generateFallbackResponse(trimmed, error, {
        greenhouse_id: greenhouseId,
        zone_id: zoneId,
      });
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        response: fallback,
      };
    }
  }

  updateConversationHistory(userMessage, aiResponse) {
    const entry = {
      timestamp: new Date().toISOString(),
      user_message: userMessage,
      ai_response_text: aiResponse.text,
      intent: aiResponse.intent,
      greenhouse_id: aiResponse.greenhouse_id,
      zone_id: aiResponse.zone_id,
      advisories: aiResponse.advisories || [],
      recommendation_id: aiResponse.recommendation_id ?? null,
      source: aiResponse.source || "local",
      actions_taken_by_ai: aiResponse.actions_taken || [],
    };
    this.conversationHistory.push(entry);
    if (this.conversationHistory.length > 20) this.conversationHistory.shift();
  }

  generateFallbackResponse(message, error, context = {}) {
    let responseText = "Xin lỗi, tôi gặp sự cố khi xử lý yêu cầu của bạn.";
    if (error?.status === HTTP_STATUS.TOO_MANY_REQUESTS) {
      responseText = "Bạn đã tương tác quá nhanh. Vui lòng chờ một lát rồi thử lại.";
    } else if (error?.isNetworkError || error?.status === 0) {
      responseText = "Không thể kết nối đến trợ lý AI. Vui lòng kiểm tra kết nối mạng của bạn.";
    } else if (error?.status === HTTP_STATUS.SERVICE_UNAVAILABLE) {
      responseText = "Trợ lý AI tạm thời không khả dụng. Vui lòng thử lại sau.";
    } else if (error?.message) {
      responseText = `Lỗi: ${String(error.message).substring(0, 150)}`;
    }

    return {
      text: responseText,
      intent: "fallback_error",
      fallback: true,
      greenhouse_id: context.greenhouse_id || DEFAULT_GREENHOUSE_ID,
      zone_id: context.zone_id || DEFAULT_ZONE_ID,
      advisories: [],
      actions_taken: [],
      actions_taken_by_ai: [],
      source: "fallback",
      timestamp: new Date().toISOString(),
    };
  }

  resetSession() {
    this.conversationHistory = [];
    this.sessionId = this.generateSessionId();
  }
}

const aiChatService = new AIChatService();
export default aiChatService;
