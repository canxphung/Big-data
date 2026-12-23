// src/utils/deviceControlService.js
import api from "./api"; // Đã được cập nhật
import { API_ENDPOINTS, ERROR_MESSAGES } from "./constants";
import { TELEGRAM_CONFIG_PATH, buildTelegramBulkUpdates, normalizeTelegramSettings } from "./telegramSettings";

class DeviceControlService {
  constructor() {
    this.deviceCache = new Map();
    this.lastStatusUpdate = new Map();
    this.operationHistory = [];
    this.statusSubscribers = new Set();

    // Safety limits (có thể lấy từ GET /system/config nếu động)
    this.safetyLimits = {
      pump: {
        maxRuntime: 1800, // seconds, from config: irrigation.pump.max_runtime
        minInterval: 3600, // seconds, from config: irrigation.pump.min_interval
        // maxDailyRuntime: 14400 // Not directly in API docs, can be app logic
      },
    };
  }

  // Helper to update cache and notify
  _updateCacheAndNotify(key, data, deviceNameForEvent) {
    this.deviceCache.set(key, data);
    this.lastStatusUpdate.set(key, Date.now());
    if (deviceNameForEvent) {
        this.notifyStatusSubscribers(deviceNameForEvent, data);
    }
  }

  async getIrrigationStatus() {
    const cacheKey = 'irrigation_status_full';
    // Consider a short TTL for this full status if frequently polled
    // if (this.isCacheValid(cacheKey, 60000)) return this.deviceCache.get(cacheKey);

    try {
      console.log("Fetching irrigation status from Core Ops:", API_ENDPOINTS.CORE_OPERATIONS.CONTROL.STATUS);
      const response = await api.get(API_ENDPOINTS.CORE_OPERATIONS.CONTROL.STATUS);
      const coreStatus = response.data; // Direct data object from API

      // Enhance status directly from what API provides
      const enhancedStatus = {
        timestamp: coreStatus.timestamp,
        pump: {
          ...coreStatus.pump,
          // Backend now provides `efficiency` and `nextAllowedStart` hopefully based on safety checks there.
          // If not, these calculations can be re-added here or done in consuming component.
          // For now, assume backend gives comprehensive data if design is to be "intelligent"
          // efficiency: this.calculatePumpEfficiency(coreStatus.pump), // Example: remove if backend provides
          // nextAllowedStart: this.calculateNextAllowedStart(coreStatus.pump, this.safetyLimits.pump.minInterval),
          recommendedAction: this.getRecommendedPumpAction(coreStatus.pump, this.safetyLimits.pump.minInterval), // UI helper
        },
        scheduler: {
          ...coreStatus.scheduler,
          // `nextScheduledEvent` and `conflictingSchedules` can be calculated in frontend or if backend gives it
          // The API response shows `schedules` array. Let's assume frontend component will process this for display
        },
        autoIrrigation: { // Naming based on component state needs to match 'auto_irrigation' from API
          ...coreStatus.auto_irrigation,
          // effectiveness/suggestions may come from AI Service or specific analytics calls rather than base status
        },
        systemHealth: this.assessSystemHealth(coreStatus), // Still useful to have client-side summary
        alerts: this.generateSystemAlerts(coreStatus),     // Client-side interpretation for UI
      };
      
      this._updateCacheAndNotify(cacheKey, enhancedStatus, 'irrigation_system');
      return { success: true, data: enhancedStatus };

    } catch (error) {
      console.error("Error fetching irrigation status (service):", error.message, error.originalError);
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        cachedData: this.deviceCache.get(cacheKey)
      };
    }
  }

  // --- DEVICE CONFIGURATION ---
  async getSystemConfiguration(path = null) {
    try {
      const url = path 
        ? `${API_ENDPOINTS.CORE_OPERATIONS.SYSTEM_CONFIG}?path=${path}`
        : API_ENDPOINTS.CORE_OPERATIONS.SYSTEM_CONFIG;
      console.log("Fetching system config from Core Ops:", url);
      const response = await api.get(url);
      // API Doc: Full config or { path, value }
      return { success: true, data: response.data };
    } catch (error) {
      console.error("Error fetching system config (service):", error.message, error.originalError);
      return { success: false, error: error.message || ERROR_MESSAGES.SERVER_ERROR };
    }
  }

  async updateSystemConfiguration(path, value) {
    try {
      console.log(`Updating system config at path: ${path} with value: ${value} via Core Ops:`, API_ENDPOINTS.CORE_OPERATIONS.SYSTEM_CONFIG);
      const response = await api.put(API_ENDPOINTS.CORE_OPERATIONS.SYSTEM_CONFIG, { path, value });
      // API Doc: { success, message, path, value } or { success: false, message, error_code }
      if (response.data.success) {
        return { success: true, data: response.data };
      } else {
        return { success: false, error: response.data.message || "Cập nhật cấu hình thất bại", details: response.data };
      }
    } catch (error) {
      console.error("Error updating system config (service):", error.message, error.originalError);
      return { success: false, error: error.message || ERROR_MESSAGES.SERVER_ERROR };
    }
  }
  
  // Get config for auto-irrigation specific settings
  async getAutoIrrigationConfig() {
    try {
        console.log("Fetching auto-irrigation config from Core Ops:", API_ENDPOINTS.CORE_OPERATIONS.CONTROL.AUTO_IRRIGATION_CONFIG);
        const response = await api.get(API_ENDPOINTS.CORE_OPERATIONS.CONTROL.AUTO_IRRIGATION_CONFIG);
        // API Doc: { enabled, min_decision_interval_seconds, moisture_thresholds, watering_durations }
        return { success: true, data: response.data };
    } catch (error) {
        console.error("Error fetching auto-irrigation config (service):", error.message, error.originalError);
        return { success: false, error: error.message || ERROR_MESSAGES.SERVER_ERROR };
    }
  }
  // Update auto-irrigation config
  async updateAutoIrrigationConfig(configData) {
      try {
          console.log("Updating auto-irrigation config via Core Ops:", API_ENDPOINTS.CORE_OPERATIONS.CONTROL.AUTO_IRRIGATION_CONFIG, configData);
          const response = await api.put(API_ENDPOINTS.CORE_OPERATIONS.CONTROL.AUTO_IRRIGATION_CONFIG, configData);
          // API Doc: { success, message, config: { ... } }
          if (response.data.success !== false) { // Check for not explicitly false
              return { success: true, data: response.data };
          } else {
              return { success: false, error: response.data.message || "Cập nhật cấu hình tưới tự động thất bại", details: response.data };
          }
      } catch (error) {
          console.error("Error updating auto-irrigation config (service):", error.message, error.originalError);
          return { success: false, error: error.message || ERROR_MESSAGES.SERVER_ERROR };
      }
  }

  // Bật/tắt tưới tự động (chỉ zone chính, xem /control/status auto_irrigation.zone)
  async setAutoIrrigation(enabled) {
    const endpoint = API_ENDPOINTS.CORE_OPERATIONS.CONTROL.AUTO_IRRIGATION_ACTION(enabled ? 'enable' : 'disable');
    try {
      const response = await api.post(endpoint);
      if (response.data?.success === false) {
        return { success: false, error: response.data?.message || "Không thể đổi chế độ tưới tự động." };
      }
      setTimeout(() => this.getIrrigationStatus(), 500);
      return { success: true, data: response.data };
    } catch (error) {
      console.error("Error toggling auto irrigation (service):", error.message, error.originalError);
      return { success: false, error: error.message || ERROR_MESSAGES.SERVER_ERROR };
    }
  }


  // --- TELEGRAM NOTIFICATIONS ---
  async getTelegramSettings() {
    const res = await this.getSystemConfiguration(TELEGRAM_CONFIG_PATH);
    if (!res.success) {
      return res;
    }
    const rawValue = res.data?.value ?? res.data;
    return { success: true, data: normalizeTelegramSettings(rawValue) };
  }

  async getTelegramStatus() {
    try {
      const response = await api.get(API_ENDPOINTS.CORE_OPERATIONS.TELEGRAM_STATUS);
      return { success: true, data: response.data };
    } catch (error) {
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        status: error.status,
      };
    }
  }

  async updateTelegramSettings(settings) {
    try {
      const updates = buildTelegramBulkUpdates(settings);
      const response = await api.put(API_ENDPOINTS.CORE_OPERATIONS.SYSTEM_CONFIG_BULK, { updates });
      if (response.data?.success !== false) {
        return { success: true, data: response.data };
      }
      return {
        success: false,
        error: response.data?.message || "Cập nhật cấu hình Telegram thất bại",
        details: response.data,
      };
    } catch (error) {
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        status: error.status,
      };
    }
  }

  async sendTelegramTest() {
    try {
      const response = await api.post(API_ENDPOINTS.CORE_OPERATIONS.TELEGRAM_TEST, {});
      if (response.data?.success !== false) {
        return { success: true, data: response.data };
      }
      return {
        success: false,
        error: response.data?.message || "Gửi thử Telegram thất bại",
        retryAfterS: response.data?.retry_after_s ?? null,
      };
    } catch (error) {
      const retryAfterS = error.originalError?.retry_after_s ?? null;
      return {
        success: false,
        error: error.message || ERROR_MESSAGES.SERVER_ERROR,
        status: error.status,
        retryAfterS,
      };
    }
  }

  // --- HELPERS --- (some were in main component, can be here or stay in component for UI formatting)
  calculatePumpEfficiency(pumpStatus) { /* ... as before or if backend provides ... */ return pumpStatus.efficiency || {efficiency: 0, unit: 'N/A'} }
  
  getRecommendedPumpAction(pumpStatus, minIntervalSeconds) {
    if (pumpStatus.is_on) return { action: 'monitor', message: 'Bơm đang chạy, theo dõi hoàn thành.', priority: 'low' };
    
    if (pumpStatus.last_off_time) {
        const timeSinceLastOffMs = Date.now() - new Date(pumpStatus.last_off_time).getTime();
        if (timeSinceLastOffMs < minIntervalSeconds * 1000) {
            const waitMinutes = Math.ceil((minIntervalSeconds * 1000 - timeSinceLastOffMs) / 60000);
            return { action: 'wait', message: `Chờ ${waitMinutes} phút trước lần chạy kế tiếp.`, priority: 'medium' };
        }
    }
    // Check for backend's nextAllowedStart info if available from /control/status
    if(pumpStatus.nextAllowedStart?.minutesRemaining > 0) {
        return { action: 'wait', message: `Chờ ${pumpStatus.nextAllowedStart.minutesRemaining} phút (theo hệ thống).`, priority: 'medium' };
    }

    return { action: 'ready', message: 'Bơm sẵn sàng hoạt động.', priority: 'low' };
  }

  assessSystemHealth(coreStatus) {
    // This is a simplified version based on available fields in Core Ops /control/status
    let score = 100;
    const factors = [];

    if (coreStatus.pump) {
        if (!coreStatus.pump.state_synced) {
            score -= 30;
            factors.push({ component: 'Bơm', status: 'warning', message: 'Trạng thái bơm chưa khớp với trạng thái thiết bị xác nhận.' });
        } else {
            factors.push({ component: 'Bơm', status: 'healthy', message: 'Đồng bộ.' });
        }
    } else {
        score -= 40; factors.push({ component: 'Bơm', status: 'critical', message: 'Không có thông tin bơm.' });
    }

    if (coreStatus.scheduler) {
        if (!coreStatus.scheduler.active) {
            score -= 20;
            factors.push({ component: 'Lập lịch', status: 'warning', message: 'Bộ lập lịch không hoạt động.' });
        } else {
            factors.push({ component: 'Lập lịch', status: 'healthy', message: 'Đang hoạt động.' });
        }
         if(coreStatus.scheduler.schedules_count === 0 && coreStatus.scheduler.active){
             factors.push({ component: 'Lập lịch', status: 'info', message: 'Bộ lập lịch hoạt động nhưng không có lịch nào.' });
         }
    } else {
         score -= 30; factors.push({ component: 'Lập lịch', status: 'warning', message: 'Không có thông tin lịch trình.' });
    }

    if (coreStatus.auto_irrigation) {
        if (!coreStatus.auto_irrigation.enabled) {
            factors.push({ component: 'Tưới tự động', status: 'info', message: 'Đang tắt. Cân nhắc bật nếu cần.' });
        } else if (!coreStatus.auto_irrigation.active) { // Enabled but not active (e.g. conditions not met)
            score -= 10;
            factors.push({ component: 'Tưới tự động', status: 'warning', message: 'Đã bật nhưng không hoạt động (có thể do điều kiện không phù hợp).' });
        } else {
            factors.push({ component: 'Tưới tự động', status: 'healthy', message: 'Đang hoạt động.' });
        }
    } else {
        factors.push({ component: 'Tưới tự động', status: 'info', message: 'Thông tin tưới tự động không khả dụng.' });
    }
    
    score = Math.max(0, Math.min(100, score));
    let statusStr = 'healthy';
    if (score < 50) statusStr = 'critical';
    else if (score < 80) statusStr = 'warning';

    return { score, status: statusStr, factors };
  }

  generateSystemAlerts(coreStatus) { /* ... as before ... */ 
    const alerts = [];
    if (coreStatus.pump && !coreStatus.pump.state_synced) {
      alerts.push({type: 'warning', component: 'Bơm', message: 'Trạng thái bơm không đồng bộ.', action: 'Kiểm tra thiết bị, MQTT bridge và Kafka (topic iot.actuator.state).'});
    }
    if (coreStatus.scheduler && !coreStatus.scheduler.active) {
      alerts.push({type: 'info', component: 'Lập lịch', message: 'Bộ lập lịch tưới đang tắt.', action: 'Bật nếu cần tưới tự động theo lịch.'});
    }
    if(coreStatus.auto_irrigation && coreStatus.auto_irrigation.enabled && !coreStatus.auto_irrigation.active){
        alerts.push({type: 'info', component: 'Tưới tự động', message: 'Chế độ tự động đã bật nhưng hiện không hoạt động.', action: 'Kiểm tra điều kiện môi trường hoặc cấu hình ngưỡng.'});
    }
    // Add more alerts based on structure from /control/status (e.g., system health check section if present)
    return alerts;
  }
  
  recordOperation(device, action, details) {
      this.operationHistory.push({device, action, timestamp: new Date().toISOString(), ...details});
      if (this.operationHistory.length > 50) this.operationHistory.shift();
  }

  notifyStatusSubscribers(deviceName, data) {
      this.statusSubscribers.forEach((callback) => {
          try {
              callback(deviceName, data);
          } catch (err) {
              console.error("Status subscriber callback error:", err);
          }
      });
  }

  subscribeToStatusUpdates(callback) {
      this.statusSubscribers.add(callback);
      return () => this.statusSubscribers.delete(callback);
  }

  getSafetyLimits(){ // Can be fetched from config if dynamic
      return this.safetyLimits;
  }
}

const deviceControlService = new DeviceControlService();
export default deviceControlService;