// src/pages/Configdevice/ConfigDevice.jsx
import React, { useState, useEffect, useCallback } from "react";
import { Link } from "react-router-dom";
import PageHeader from "../../components/PageHeader";
import deviceControlService from "../../utils/deviceControlService"; // Updated service
import { Clock, Sun, Settings, Droplet, Power, Zap, AlertTriangle, CheckCircle, RefreshCw, Info, Send, Bell, Lock } from "lucide-react";
import Modal from "../../components/Modal";
import { Card } from "../../components/ui/Card";
import Button from "../../components/ui/Button";
import StatusBadge from "../../components/ui/StatusBadge";
import { PermissionGate } from "../../contexts/AuthContext";
import { useAuth, PERMISSIONS } from "../../contexts/authContextStore";
import NotificationToast from "../../components/NotificationToast";
import {
  DEFAULT_TELEGRAM_SETTINGS,
  TELEGRAM_RULE_OPTIONS,
  TELEGRAM_SEVERITY_OPTIONS,
  canManageTelegram,
  describeTelegramTestTarget,
  formatMissingTelegramEnv,
  normalizeTelegramSettings,
  shouldShowTelegramGlobalFilters,
  toggleTelegramListValue,
} from "../../utils/telegramSettings";

const ConfigDevice = () => {
  const { hasPermission, hasRole } = useAuth();
  const canWriteTelegram = canManageTelegram(hasRole);
  const [isLoading, setIsLoading] = useState(true);
  const [notification, setNotification] = useState({ show: false, message: "", type: "success" });

  // --- Pump State ---
  const [pumpRunning, setPumpRunning] = useState(false);
  const [pumpSpeed, setPumpSpeed] = useState(50); // UI state, sent on demand
  const [pumpMode, setPumpMode] = useState("manual"); // 'manual' or 'auto' from irrigation.auto.enabled
  const [pumpSystemData, setPumpSystemData] = useState(null); // Store full pump data from /control/status

  // --- Light State (NEEDS API CONFIRMATION) ---
  const [lightOn, setLightOn] = useState(false);
  const [lightIntensity, setLightIntensity] = useState(50); // UI state
  const [lightMode, setLightMode] = useState("manual"); // Needs backend state if light has auto mode
  // const [lightSystemData, setLightSystemData] = useState(null); // For full light device data

  // --- Thresholds (for auto modes, fetched from /system/config or /control/auto) ---
  // Pump (moisture based)
  const [moistureThresholds, setMoistureThresholds] = useState({ critical: 20, low: 30, optimal: 50 });
  const [originalMoistureThresholds, setOriginalMoistureThresholds] = useState({ critical: 20, low: 30, optimal: 50 }); // For modal reset

  // Light (lux based)
  const [lightSensorThresholds, setLightSensorThresholds] = useState({ min: 200, max: 10000, optimal_min: 1000, optimal_max: 7000 });
  const [originalLightSensorThresholds, setOriginalLightSensorThresholds] = useState({ min: 200, max: 10000, optimal_min: 1000, optimal_max: 7000 });

  // Modals
  const [showMoistureModal, setShowMoistureModal] = useState(false);
  const [showLightModal, setShowLightModal] = useState(false);

  // --- Telegram Notification Settings ---
  const [telegramSettings, setTelegramSettings] = useState(DEFAULT_TELEGRAM_SETTINGS);
  const [telegramStatus, setTelegramStatus] = useState(null);
  const [telegramLoading, setTelegramLoading] = useState(false);
  const [telegramSaving, setTelegramSaving] = useState(false);
  const [telegramTesting, setTelegramTesting] = useState(false);
  const [telegramFeedback, setTelegramFeedback] = useState(null);
  const [telegramCooldownS, setTelegramCooldownS] = useState(0);
  const showTelegramGlobalFilters = shouldShowTelegramGlobalFilters(telegramStatus);
  const telegramTestHint = describeTelegramTestTarget(telegramStatus);
  
  // Debounce timers (still useful for sliders if not sending every change immediately)
  const [pumpDebounceTimer, setPumpDebounceTimer] = useState(null);
  const [lightDebounceTimer, setLightDebounceTimer] = useState(null);


  const showToast = (message, type = "success") => {
    setNotification({ show: true, message, type, onClose: () => setNotification(prev => ({ ...prev, show: false })) });
  };

  const fetchTelegramData = useCallback(async () => {
    setTelegramLoading(true);
    try {
      const [settingsRes, statusRes] = await Promise.all([
        deviceControlService.getTelegramSettings(),
        deviceControlService.getTelegramStatus(),
      ]);
      if (settingsRes.success && settingsRes.data) {
        setTelegramSettings(normalizeTelegramSettings(settingsRes.data));
      } else {
        setTelegramFeedback({ type: "error", message: settingsRes.error || "Không thể tải cấu hình Telegram." });
      }
      if (statusRes.success && statusRes.data) {
        setTelegramStatus(statusRes.data);
      } else {
        setTelegramStatus(null);
        setTelegramFeedback((prev) => prev || { type: "error", message: statusRes.error || "Không thể kiểm tra trạng thái sẵn sàng Telegram." });
      }
    } finally {
      setTelegramLoading(false);
    }
  }, []);

  useEffect(() => {
    if (telegramCooldownS <= 0) return undefined;
    const timer = setTimeout(() => setTelegramCooldownS((s) => Math.max(0, s - 1)), 1000);
    return () => clearTimeout(timer);
  }, [telegramCooldownS]);

  const fetchAllStatusAndConfig = useCallback(async () => {
    setIsLoading(true);
    let failCount = 0;
    try {
      // 1. Get full irrigation status (includes pump status and auto_irrigation.enabled for pumpMode)
      const statusRes = await deviceControlService.getIrrigationStatus();
      if (statusRes.success && statusRes.data) {
        const { pump, autoIrrigation } = statusRes.data;
        if (pump) {
          setPumpSystemData(pump);
          setPumpRunning(pump.is_on);
          // pump.speed_percent or similar would be ideal from backend if pump has variable speed GET.
          // For now, pumpSpeed is a local UI state.
        }
        if (autoIrrigation) {
          setPumpMode(autoIrrigation.enabled ? "auto" : "manual");
        }
      } else {
        failCount++;
        showToast(statusRes.error || "Không thể tải trạng thái hệ thống tưới.", "error");
      }

      // 2. Get Light Status (NEEDS API CONFIRMATION for light-specific status)
      // const lightStatusRes = await deviceControlService.getLightStatus();
      // if (lightStatusRes.success && lightStatusRes.data) {
      //   setLightSystemData(lightStatusRes.data);
      //   setLightOn(lightStatusRes.data.is_on);
      //   // setLightIntensity(lightStatusRes.data.intensity_percent);
      //   // setLightMode(lightStatusRes.data.auto_mode_enabled ? "auto" : "manual");
      // } else {
      //   // If no specific light status API, can rely on sensor data if it implies light is on/off
      //   // Or, if light state is only controlled via frontend, local state is fine.
      //   console.warn("Could not fetch specific light status:", lightStatusRes.error);
      // }
      
      // 3. Get Auto-Irrigation Config (for moisture thresholds for pump's auto mode)
      const autoConfigRes = await deviceControlService.getAutoIrrigationConfig(); // Calls GET /control/auto
      if (autoConfigRes.success && autoConfigRes.data?.moisture_thresholds) {
        setMoistureThresholds(autoConfigRes.data.moisture_thresholds);
        setOriginalMoistureThresholds(autoConfigRes.data.moisture_thresholds);
      } else {
         failCount++;
         showToast(autoConfigRes.error || "Không thể tải cấu hình tưới tự động.", "error");
      }

      // 4. Get System Config (for light sensor thresholds for light's auto mode)
      const lightConfigRes = await deviceControlService.getSystemConfiguration("sensors.light.thresholds");
      if (lightConfigRes.success && lightConfigRes.data?.value) { // path specific response {path, value}
        setLightSensorThresholds(lightConfigRes.data.value);
        setOriginalLightSensorThresholds(lightConfigRes.data.value);
      } else {
         failCount++;
         // Don't show error if path simply not found vs. actual API error
         if(lightConfigRes.error && !lightConfigRes.error.includes("not found")) {
            showToast(lightConfigRes.error || "Không thể tải cấu hình ngưỡng sáng.", "error");
         } else if (!lightConfigRes.data?.value) {
            console.warn("Light sensor thresholds not found in config or API error:", lightConfigRes.error);
         }
      }

      if (failCount === 0) showToast("Tải cấu hình thành công!", "success")

    } catch (error) { // Catch errors from the service calls themselves if not handled inside
      console.error("Critical error fetching initial device configs:", error);
      showToast("Lỗi nghiêm trọng khi tải dữ liệu cấu hình.", "error");
    } finally {
      setIsLoading(false);
    }
  }, []); // useCallback dependencies are empty as it's a "load on mount" type function

  useEffect(() => {
    fetchAllStatusAndConfig();
    fetchTelegramData();
  }, [fetchAllStatusAndConfig, fetchTelegramData]);

  // --- TELEGRAM ACTIONS ---
  const handleToggleTelegramField = (field) => {
    if (!canWriteTelegram) {
      showToast("Chỉ quản trị viên hoặc quản lý mới được thay đổi cấu hình Telegram.", "error");
      return;
    }
    setTelegramSettings((prev) => ({ ...prev, [field]: !prev[field] }));
    setTelegramFeedback(null);
  };

  const handleToggleTelegramFilter = (field, value) => {
    if (!canWriteTelegram) {
      showToast("Chỉ quản trị viên hoặc quản lý mới được thay đổi cấu hình Telegram.", "error");
      return;
    }
    setTelegramSettings((prev) => ({ ...prev, [field]: toggleTelegramListValue(prev[field], value) }));
    setTelegramFeedback(null);
  };

  const handleSaveTelegramSettings = async () => {
    if (!canWriteTelegram) {
      showToast("Chỉ quản trị viên hoặc quản lý mới được thay đổi cấu hình Telegram.", "error");
      return;
    }
    setTelegramSaving(true);
    setTelegramFeedback(null);
    const result = await deviceControlService.updateTelegramSettings(telegramSettings);
    setTelegramSaving(false);
    if (result.success) {
      setTelegramFeedback({ type: "success", message: "Đã lưu cấu hình thông báo Telegram." });
      showToast("Lưu cấu hình Telegram thành công!", "success");
      await fetchTelegramData();
    } else {
      const msg = result.error || "Không thể lưu cấu hình Telegram.";
      setTelegramFeedback({ type: "error", message: msg });
      showToast(msg, "error");
    }
  };

  const handleSendTelegramTest = async () => {
    if (!canWriteTelegram) {
      showToast("Chỉ quản trị viên hoặc quản lý mới được gửi thử Telegram.", "error");
      return;
    }
    setTelegramTesting(true);
    setTelegramFeedback(null);
    const result = await deviceControlService.sendTelegramTest();
    setTelegramTesting(false);
    if (result.success) {
      const msg = result.data?.message || "Đã gửi tin nhắn kiểm thử tới Telegram.";
      setTelegramFeedback({ type: "success", message: msg });
      showToast(msg, "success");
    } else {
      const msg = result.error || "Gửi thử Telegram thất bại.";
      if (result.retryAfterS && Number(result.retryAfterS) > 0) {
        setTelegramCooldownS(Math.ceil(Number(result.retryAfterS)));
      }
      setTelegramFeedback({ type: "error", message: msg });
      showToast(msg, "error");
    }
  };

  // --- PUMP ACTIONS ---
  const handleTogglePump = async () => {
    if (pumpMode === "auto") {
      showToast("Bơm đang ở chế độ tự động. Chuyển sang thủ công để điều khiển.", "info");
      return;
    }
    if (!hasPermission(PERMISSIONS.CONTROL_IRRIGATION)) { // Using CONTROL_IRRIGATION
      showToast("Bạn không có quyền điều khiển bơm.", "error");
      return;
    }
    
    const action = pumpRunning ? 'off' : 'on';
    // For 'on', if we want to use the current pumpSpeed slider value:
    // We need to confirm if `POST /control/pump/on` API can take speed or if there's a separate API for setting speed
    // Currently, API doc `POST /control/pump/on?duration=X` doesn't mention speed.
    // Let's assume for now pump runs at a default speed, or its speed is managed by another mechanism not in API.
    // If you pass `duration=0` or very small for a speed change, it might just run for that short time.
    // Backend needs to support setting speed for manual "ON" or have an "ADJUST_SPEED" endpoint.
    // For now, toggle only changes on/off. Speed slider could set a *target* speed for the *next* ON operation.
    
    showToast(`Đang ${action === 'on' ? 'bật' : 'tắt'} bơm...`, "info");
    setIsLoading(true);
    const result = await deviceControlService.controlPump(action, { duration: action === 'on' ? 300 : null }); // Default 5 min if turning on
    setIsLoading(false);

    if (result.success) {
      showToast(`Bơm đã ${action === 'on' ? 'BẬT' : 'TẮT'} thành công. (${result.data.message || ''})`, "success");
      // State (pumpRunning) will be updated by fetchAllStatusAndConfig or specific getPumpStatus in service
    } else {
      showToast(`Lỗi khi ${action === 'on' ? 'bật' : 'tắt'} bơm: ${result.error}. ${result.details?.reason || ''} ${result.details?.time_remaining ? `(Chờ ${Math.ceil(result.details.time_remaining/60)} phút)`: '' }`, "error");
    }
  };
  
  const sendPumpSpeedToServer = async (speedValue) => {
    // THIS FUNCTION NEEDS A CONFIRMED API ENDPOINT
    // Example: API `POST /control/pump/set-speed` with body `{ speed_percent: X }`
    // OR, if `POST /control/pump/on` accepts speed.
    // For now, this function won't make an API call if pump is ON and in manual mode.
    // It would be part of the 'ON' command.
    console.log(`(Simulated) Pump speed set to: ${speedValue}% via API if pump is running & manual.`);
    // try {
    //   await api.post(API_ENDPOINTS.CORE_OPERATIONS.SET_PUMP_SPEED_ENDPOINT, { value: speedValue / 100 });
    //   showToast(`Tốc độ bơm đã được yêu cầu: ${speedValue}%`, "info");
    // } catch (error) { /* ... */ }
  };
  const handlePumpSpeedChange = (newSpeed) => {
    if (!hasPermission(PERMISSIONS.CONFIGURE_DEVICES)) { /* or CONTROL_IRRIGATION if speed is part of control */
      showToast("Bạn không có quyền thay đổi tốc độ bơm.", "error");
      return;
    }
    setPumpSpeed(newSpeed); // Update UI state
    if (pumpMode === "manual" && pumpRunning) { // Only send if pump is ON and in MANUAL mode
      if (pumpDebounceTimer) clearTimeout(pumpDebounceTimer);
      setPumpDebounceTimer(setTimeout(() => sendPumpSpeedToServer(newSpeed), 700));
    }
  };


  // --- LIGHT ACTIONS (NEEDS API CONFIRMATION) ---
  const handleToggleLight = async () => {
    if (lightMode === "auto") {
      showToast("Đèn đang ở chế độ tự động. Chuyển thủ công để điều khiển.", "info");
      return;
    }
    if (!hasPermission(PERMISSIONS.CONTROL_IRRIGATION)) { // Assuming same perm, or create PERMISSIONS.CONTROL_LIGHTING
      showToast("Bạn không có quyền điều khiển đèn.", "error");
      return;
    }
    const newLightState = !lightOn;
    showToast(`Đang ${newLightState ? 'bật' : 'tắt'} đèn...`, "info");
    setIsLoading(true);
    // Pass current intensity if turning on
    const result = await deviceControlService.controlLight(newLightState ? 'on' : 'off', { intensity: newLightState ? lightIntensity : 0 });
    setIsLoading(false);
    if (result.success) {
      setLightOn(newLightState); // Optimistic update, or re-fetch status
      showToast(`Đèn đã ${newLightState ? "BẬT" : "TẮT"}.`, "success");
    } else {
      showToast(`Lỗi ${newLightState ? "bật" : "tắt"} đèn: ${result.error}`, "error");
    }
  };

  const sendLightIntensityToServer = async (intensityValue) => {
    // Assumes deviceControlService.controlLight('on', { intensity }) handles this
    // or there's a specific "set_intensity" API.
    console.log(`(Simulated) Light intensity set to: ${intensityValue}% via API if light is running & manual.`);
    // Example:
    // const result = await deviceControlService.controlLight('set_intensity', { intensity: intensityValue });
    // if (result.success) showToast(...) else showToast(..., "error");
  };
  const handleLightIntensityChange = (newIntensity) => {
     if (!hasPermission(PERMISSIONS.CONFIGURE_DEVICES)) {
      showToast("Bạn không có quyền thay đổi cường độ sáng.", "error");
      return;
    }
    setLightIntensity(newIntensity);
    if (lightMode === "manual" && lightOn) {
        if (lightDebounceTimer) clearTimeout(lightDebounceTimer);
        setLightDebounceTimer(setTimeout(() => sendLightIntensityToServer(newIntensity), 700));
    }
  };

  // --- MODE TOGGLES ---
  const handleToggleDeviceMode = async (deviceType, currentMode) => {
    if (!hasPermission(PERMISSIONS.CONFIGURE_DEVICES)) {
      showToast(`Bạn không có quyền thay đổi chế độ ${deviceType === 'pump' ? 'bơm' : 'đèn'}.`, "error");
      return;
    }
    const newMode = currentMode === "manual" ? "auto" : "manual";
    showToast(`Đang chuyển chế độ ${deviceType === 'pump' ? 'bơm' : 'đèn'} sang ${newMode}...`, "info");
    setIsLoading(true);
    const result = await deviceControlService.setDeviceMode(deviceType, newMode);
    setIsLoading(false);
    
    if (result.success) {
      showToast(`Chế độ ${deviceType === 'pump' ? 'bơm' : 'đèn'} đã chuyển sang ${newMode === "auto" ? "Tự động" : "Thủ công"}.`, "success");
      if (deviceType === 'pump') setPumpMode(newMode);
      if (deviceType === 'light') setLightMode(newMode);
      // fetchAllStatusAndConfig(); // Re-fetch to confirm state from backend
    } else {
      showToast(`Lỗi cập nhật chế độ ${deviceType === 'pump' ? 'bơm' : 'đèn'}: ${result.error}.`, "error");
    }
  };

  // --- SAVE THRESHOLDS ---
  const handleSaveMoistureThreshold = async () => {
    if (!hasPermission(PERMISSIONS.CONFIGURE_DEVICES)) {
      showToast("Bạn không có quyền cấu hình ngưỡng.", "error"); return;
    }
    if (parseFloat(moistureThresholds.low) <= parseFloat(moistureThresholds.critical) || 
        parseFloat(moistureThresholds.optimal) <= parseFloat(moistureThresholds.low)) {
        showToast("Thứ tự ngưỡng độ ẩm không hợp lệ (Critical < Low < Optimal).", "error"); return;
    }
    setIsLoading(true);
    // PUT to /control/auto for the entire auto-irrigation config block
    const currentAutoConfig = await deviceControlService.getAutoIrrigationConfig();
    let payload = { moisture_thresholds: moistureThresholds };
    if (currentAutoConfig.success && currentAutoConfig.data) {
        payload = { ...currentAutoConfig.data, moisture_thresholds: moistureThresholds };
    } else {
        showToast("Không lấy được cấu hình tưới tự động hiện tại, chỉ cập nhật ngưỡng.", "warning");
    }

    const result = await deviceControlService.updateAutoIrrigationConfig(payload);
    setIsLoading(false);
    if (result.success) {
      setOriginalMoistureThresholds(moistureThresholds);
      showToast("Lưu ngưỡng độ ẩm đất thành công!", "success");
      setShowMoistureModal(false);
    } else {
      showToast(`Lỗi lưu ngưỡng độ ẩm: ${result.error}. ${result.details?.message || ''}`, "error");
    }
  };
  
  const handleSaveLightThreshold = async () => {
    if (!hasPermission(PERMISSIONS.CONFIGURE_DEVICES)) {
      showToast("Bạn không có quyền cấu hình ngưỡng.", "error"); return;
    }
     if (parseFloat(lightSensorThresholds.optimal_min) <= parseFloat(lightSensorThresholds.min) || 
        parseFloat(lightSensorThresholds.max) <= parseFloat(lightSensorThresholds.optimal_max) ||
        parseFloat(lightSensorThresholds.optimal_max) <= parseFloat(lightSensorThresholds.optimal_min) ) {
        showToast("Thứ tự ngưỡng ánh sáng không hợp lệ.", "error"); return;
    }
    setIsLoading(true);
    // PUT to /system/config for path "sensors.light.thresholds"
    const result = await deviceControlService.updateSystemConfiguration("sensors.light.thresholds", lightSensorThresholds);
    setIsLoading(false);
    if (result.success) {
      setOriginalLightSensorThresholds(lightSensorThresholds);
      showToast("Lưu ngưỡng ánh sáng thành công!", "success");
      setShowLightModal(false);
    } else {
      showToast(`Lỗi lưu ngưỡng ánh sáng: ${result.error}. ${result.details?.message || ''}`, "error");
    }
  };
  
  // Logic auto control đã được loại bỏ vì giả định backend xử lý dựa trên config enabled/disabled.

  if (isLoading && !pumpSystemData) {
    return (
      <div className="flex flex-col items-center justify-center py-16" role="status" aria-live="polite">
        <div className="h-10 w-10 animate-spin rounded-full border-2 border-border border-t-brand-700" />
        <p className="mt-4 text-base text-ink-muted">Đang tải cấu hình & trạng thái thiết bị...</p>
      </div>
    );
  }
  
  // Render helper for sliders
  const renderSlider = (id, label, value, onChange, min, max, unit, disabled) => (
    <div>
      <label htmlFor={id} className="block text-sm font-medium text-ink mb-1">
        {label}: {value}{unit}
      </label>
      <input type="range" id={id} min={min} max={max} value={value || 0}
        onChange={(e) => onChange(parseInt(e.target.value))}
        className={`w-full h-2 bg-gray-200 rounded-lg appearance-none cursor-pointer accent-brand-600
                    ${disabled ? 'opacity-50 cursor-not-allowed' : ''}`}
        disabled={disabled || isLoading}
      />
    </div>
  );
  
  // Render helper for mode toggle switch
  const renderModeSwitch = (id, label, currentMode, onToggle) => (
    <div className="flex items-center justify-between mt-4 pt-4 border-t border-border">
      <label htmlFor={id} className="text-sm font-medium text-ink">{label} (Tự động)</label>
      <button
        type="button"
        role="switch"
        aria-checked={currentMode === 'auto'}
        id={id}
        onClick={onToggle}
        disabled={isLoading}
        className={`relative inline-flex items-center h-6 rounded-full w-11 transition-colors duration-200 ease-in-out
                    disabled:opacity-70 ${currentMode === 'auto' ? 'bg-brand-600' : 'bg-gray-300'}`}
      >
        <span className={`inline-block w-4 h-4 transform bg-white rounded-full transition-transform duration-200 ease-in-out
                        ${currentMode === 'auto' ? 'translate-x-6' : 'translate-x-1'}`} />
      </button>
    </div>
  );

  return (
    <div>
      {notification.show && (
        <NotificationToast
          message={notification.message} type={notification.type} onClose={notification.onClose}
        />
      )}
      <div>
          <PageHeader
            title="Cấu hình thiết bị"
            icon={Settings}
            description="Điều khiển thủ công, chuyển chế độ tự động và thiết lập ngưỡng cảm biến."
            actions={(
              <button
                type="button"
                onClick={fetchAllStatusAndConfig}
                disabled={isLoading}
                className="inline-flex items-center px-3 py-2 bg-brand-700 text-white font-semibold rounded-lg hover:bg-brand-800 transition-colors disabled:opacity-50 text-sm"
              >
                <RefreshCw className={`w-4 h-4 mr-2 ${isLoading ? 'animate-spin' : ''}`} aria-hidden="true" />
                {isLoading ? 'Đang tải...' : 'Tải lại tất cả'}
              </button>
            )}
          />
          

          <div className="grid grid-cols-1 md:grid-cols-2 gap-6 mb-8">
            {/* Pump Control Card */}
            <div className="bg-surface p-5 sm:p-6 rounded-xl shadow-sm border border-border">
              <div className="flex justify-between items-center mb-4">
                <div className="flex items-center"><div className="bg-brand-100 rounded-full p-3 mr-3"><Droplet className="text-brand-600 w-6 h-6" aria-hidden="true" /></div><h2 className="text-xl font-semibold text-ink">Bơm nước</h2></div>
                <PermissionGate permission={PERMISSIONS.CONFIGURE_DEVICES}>
                    <button type="button" className="p-2 rounded-full hover:bg-surface-muted transition-colors" onClick={() => setShowMoistureModal(true)} aria-label="Cấu hình ngưỡng độ ẩm" disabled={isLoading}> <Settings className="w-5 h-5 text-ink-subtle" aria-hidden="true" /></button>
                </PermissionGate>
              </div>
              <div className="grid grid-cols-2 gap-4 mb-6 text-sm">
                <div className={`bg-surface-subtle rounded-lg p-3 border-l-4 ${pumpRunning ? 'border-status-ok' : 'border-status-critical'}`}><p className="text-xs text-ink-subtle uppercase">Trạng thái</p><p className={`font-semibold ${pumpRunning ? "text-status-ok-text" : "text-status-critical-text"}`}>{pumpRunning ? "Đang chạy" : "Đã tắt"}</p></div>
                <div className="bg-surface-subtle rounded-lg p-3 border-l-4 border-brand-500"><p className="text-xs text-ink-subtle uppercase">Chế độ</p><p className="font-semibold text-brand-700">{pumpMode === "manual" ? "Thủ công" : "Tự động"}</p></div>
              </div>
              <PermissionGate permission={PERMISSIONS.CONTROL_IRRIGATION}>
                <div className="mb-4"><button type="button" onClick={handleTogglePump} disabled={isLoading || (pumpMode === 'auto')} className={`w-full py-2.5 px-4 rounded-lg font-semibold transition-all flex items-center justify-center ${pumpMode === 'auto' ? 'bg-surface-muted text-ink-subtle cursor-not-allowed' : (pumpRunning ? 'bg-danger-700 hover:bg-danger-800 text-white' : 'bg-brand-700 hover:bg-brand-800 text-white')}`}><Power className="w-5 h-5 mr-2" aria-hidden="true" />{pumpRunning ? "TẮT BƠM" : "BẬT BƠM"}</button></div>
              </PermissionGate>
              <PermissionGate permission={PERMISSIONS.CONFIGURE_DEVICES}>
                 {renderSlider("pumpSpeed", "Tốc độ bơm (mục tiêu)", pumpSpeed, handlePumpSpeedChange, 0, 100, "%", pumpMode === 'auto')}
              </PermissionGate>
              <PermissionGate permission={PERMISSIONS.CONFIGURE_DEVICES}>
                {renderModeSwitch("pumpModeToggle", "Chế độ bơm", pumpMode, () => handleToggleDeviceMode('pump', pumpMode))}
              </PermissionGate>
            </div>

            {/* Light System Control Card */}
            <div className="bg-surface p-5 sm:p-6 rounded-xl shadow-sm border border-border">
              <div className="flex justify-between items-center mb-4">
                <div className="flex items-center"><div className="bg-amber-100 rounded-full p-3 mr-3"><Sun className="text-amber-600 w-6 h-6" aria-hidden="true" /></div><h2 className="text-xl font-semibold text-ink">Hệ thống đèn</h2></div>
                <PermissionGate permission={PERMISSIONS.CONFIGURE_DEVICES}>
                    <button type="button" className="p-2 rounded-full hover:bg-surface-muted transition-colors" onClick={() => setShowLightModal(true)} aria-label="Cấu hình ngưỡng sáng" disabled={isLoading}><Settings className="w-5 h-5 text-ink-subtle" aria-hidden="true" /></button>
                </PermissionGate>
              </div>
               <div className="grid grid-cols-2 gap-4 mb-6 text-sm">
                <div className={`bg-surface-subtle rounded-lg p-3 border-l-4 ${lightOn ? 'border-status-ok' : 'border-status-critical'}`}><p className="text-xs text-ink-subtle uppercase">Trạng thái</p><p className={`font-semibold ${lightOn ? "text-status-ok-text" : "text-status-critical-text"}`}>{lightOn ? "Đang bật" : "Đã tắt"}</p></div>
                <div className="bg-surface-subtle rounded-lg p-3 border-l-4 border-amber-500"><p className="text-xs text-ink-subtle uppercase">Chế độ</p><p className="font-semibold text-amber-700">{lightMode === "manual" ? "Thủ công" : "Tự động"}</p></div>
              </div>
              <PermissionGate permission={PERMISSIONS.MANAGE_DEVICES}>
                <div className="mb-4"><button type="button" onClick={handleToggleLight} disabled={isLoading || lightMode === 'auto'} className={`w-full py-2.5 px-4 rounded-lg font-semibold transition-all flex items-center justify-center ${lightMode === 'auto' ? 'bg-gray-300 text-gray-600 cursor-not-allowed' : (lightOn ? 'bg-red-600 hover:bg-red-700 text-white' : 'bg-amber-600 hover:bg-amber-700 text-white')}`}><Zap className="w-5 h-5 mr-2" aria-hidden="true" />{lightOn ? "TẮT ĐÈN" : "BẬT ĐÈN"}</button></div>
              </PermissionGate>
               <PermissionGate permission={PERMISSIONS.CONFIGURE_DEVICES}>
                {renderSlider("lightIntensity", "Cường độ sáng", lightIntensity, handleLightIntensityChange, 0, 100, "%", lightMode === 'auto')}
              </PermissionGate>
              <PermissionGate permission={PERMISSIONS.CONFIGURE_DEVICES}>
                {renderModeSwitch("lightModeToggle", "Chế độ đèn", lightMode, () => handleToggleDeviceMode('light', lightMode))}
              </PermissionGate>
            </div>
          </div>
          
          <PermissionGate permission={PERMISSIONS.CONFIGURE_DEVICES}>
            <div className="bg-surface rounded-xl shadow-sm border border-border p-5 sm:p-6">
                <h2 className="text-xl font-semibold mb-6 text-center text-ink">Cấu hình ngưỡng tự động</h2>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                    <div className="border border-border rounded-lg p-4 hover:shadow-md transition-shadow"><div className="flex items-center mb-2"><Droplet className="w-5 h-5 text-brand-700 mr-2" aria-hidden="true"/><h3 className="text-lg font-medium text-ink">Ngưỡng độ ẩm đất (cho bơm)</h3></div><p className="text-sm text-ink-muted mb-3">Bơm sẽ tự động dựa trên các ngưỡng này khi ở chế độ tự động.</p><p className="text-sm mb-2 tabular-nums">Nguy cấp: {moistureThresholds.critical}%, Thấp: {moistureThresholds.low}%, Tối ưu: {moistureThresholds.optimal}%</p><button type="button" onClick={() => setShowMoistureModal(true)} disabled={isLoading} className="w-full mt-2 px-4 py-2 bg-brand-700 text-white font-semibold text-sm rounded-lg hover:bg-brand-800 transition disabled:opacity-60">Thay đổi</button></div>
                    <div className="border border-border rounded-lg p-4 hover:shadow-md transition-shadow"><div className="flex items-center mb-2"><Sun className="w-5 h-5 text-status-warning mr-2" aria-hidden="true"/><h3 className="text-lg font-medium text-ink">Ngưỡng ánh sáng (cho đèn)</h3></div><p className="text-sm text-ink-muted mb-3">Đèn sẽ tự động dựa trên các ngưỡng này khi ở chế độ tự động (nếu được hỗ trợ).</p><p className="text-sm mb-2 tabular-nums">Tối thiểu: {lightSensorThresholds.min} Lux, Tối đa: {lightSensorThresholds.max} Lux</p><button type="button" onClick={() => setShowLightModal(true)} disabled={isLoading} className="w-full mt-2 px-4 py-2 bg-brand-700 text-white font-semibold text-sm rounded-lg hover:bg-brand-800 transition disabled:opacity-60">Thay đổi</button></div>
                </div>
            </div>
          </PermissionGate>

          {/* Telegram Two-Way Notification Section */}
          <Card className="mt-6 sm:mt-8">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
              <div className="flex items-start gap-3">
                <div className="rounded-full bg-brand-100 p-2.5 text-brand-700 shrink-0">
                  <Bell className="h-5 w-5" aria-hidden="true" />
                </div>
                <div className="min-w-0">
                  <h2 className="text-lg font-semibold text-ink sm:text-xl">Thông báo & Bot Telegram</h2>
                  <p className="mt-0.5 text-sm text-ink-muted">
                    Công tắc tổng bật/tắt bot và cảnh báo cho mọi tài khoản. Mỗi người tự liên kết chat và chọn loại cảnh báo muốn nhận tại{" "}
                    <Link to="/profile" className="font-semibold text-brand-700 hover:underline">
                      trang Hồ sơ
                    </Link>.
                  </p>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2 shrink-0">
                <StatusBadge
                  status={
                    !telegramStatus
                      ? "unknown"
                      : !telegramStatus.configured
                        ? "warning"
                        : telegramStatus.effective_enabled
                          ? "normal"
                          : "unknown"
                  }
                  label={
                    !telegramStatus
                      ? "Chưa rõ trạng thái"
                      : !telegramStatus.configured
                        ? "Thiếu cấu hình"
                        : telegramStatus.effective_enabled
                          ? "Đang bật"
                          : "Đang tắt"
                  }
                />
                <Button variant="secondary" size="sm" onClick={fetchTelegramData} disabled={telegramLoading || telegramSaving || telegramTesting}>
                  <RefreshCw className={`h-3.5 w-3.5 ${telegramLoading ? "animate-spin" : ""}`} aria-hidden="true" />
                  Làm mới
                </Button>
              </div>
            </div>

            {telegramStatus && (
              <div className="mt-4 grid grid-cols-2 gap-2 text-xs sm:grid-cols-3 lg:grid-cols-6">
                {[
                  { label: "Bot token", ok: telegramStatus.token_configured },
                  { label: "Tự liên kết (/link)", ok: telegramStatus.self_link_configured },
                  { label: "Chat vận hành (tùy chọn)", ok: telegramStatus.chat_id_configured },
                  { label: "Ánh xạ user (cũ)", ok: telegramStatus.user_map_configured && telegramStatus.user_map_valid },
                  { label: "Auth nội bộ", ok: telegramStatus.auth_secret_configured },
                  { label: "Kafka cảnh báo", ok: telegramStatus.kafka_configured },
                ].map((item) => (
                  <div
                    key={item.label}
                    className={`flex items-center gap-1.5 rounded-lg border px-2.5 py-2 ${
                      item.ok
                        ? "border-border bg-surface-subtle text-status-ok-text"
                        : "border-border bg-surface-subtle text-ink-muted"
                    }`}
                  >
                    {item.ok ? (
                      <CheckCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                    ) : (
                      <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-status-warning" aria-hidden="true" />
                    )}
                    <span className="truncate font-medium">{item.label}</span>
                  </div>
                ))}
              </div>
            )}

            {telegramStatus && telegramStatus.linked_chats_count !== null && telegramStatus.linked_chats_count !== undefined && (
              <div className="mt-3 flex flex-col gap-2 rounded-lg border border-border bg-surface-subtle px-3.5 py-2.5 text-xs text-ink-muted sm:flex-row sm:items-center sm:justify-between">
                <span>
                  Liên kết tự phục vụ: <strong className="text-ink">{telegramStatus.linked_chats_count}</strong> chat ·{" "}
                  <strong className="text-ink">{telegramStatus.linked_users_count ?? 0}</strong> tài khoản
                  {telegramStatus.bot_username ? (
                    <>
                      {" "}· Bot <code className="font-mono text-ink">@{telegramStatus.bot_username}</code>
                    </>
                  ) : null}
                </span>
                <Link to="/profile" className="font-semibold text-brand-700 hover:underline shrink-0">
                  Quản lý liên kết của tôi →
                </Link>
              </div>
            )}

            {telegramStatus?.missing?.length > 0 && (
              <div className="mt-3 flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                <span>
                  Chưa sẵn sàng gửi/nhận tin. Thiếu biến môi trường: {formatMissingTelegramEnv(telegramStatus.missing)}.
                </span>
              </div>
            )}

            {!canWriteTelegram && (
              <div className="mt-3 flex items-start gap-2 rounded-lg border border-border bg-surface-subtle p-3 text-xs text-ink-muted">
                <Lock className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                <span>Chỉ quản trị viên hoặc quản lý mới được thay đổi cấu hình hoặc gửi thử Telegram.</span>
              </div>
            )}

            <div className="mt-5 space-y-5">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="flex items-center justify-between gap-3 rounded-lg border border-border p-3.5">
                  <div>
                    <label htmlFor="telegramEnabledToggle" className="block text-sm font-medium text-ink">
                      Bật Telegram hai chiều
                    </label>
                    <p className="text-xs text-ink-muted">Khi tắt sẽ ngừng gửi cảnh báo và nhận lệnh từ bot cho mọi chat đã liên kết.</p>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={telegramSettings.enabled}
                    id="telegramEnabledToggle"
                    onClick={() => handleToggleTelegramField("enabled")}
                    disabled={!canWriteTelegram || telegramSaving || telegramLoading}
                    className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                      telegramSettings.enabled ? "bg-brand-600" : "bg-gray-300"
                    }`}
                  >
                    <span
                      className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
                        telegramSettings.enabled ? "translate-x-6" : "translate-x-1"
                      }`}
                    />
                  </button>
                </div>
              </div>

              {showTelegramGlobalFilters ? (
              <div className="space-y-5 rounded-lg border border-border p-3.5 sm:p-4">
                <div>
                  <p className="text-sm font-semibold text-ink">Bộ lọc cho nhóm vận hành</p>
                  <p className="mt-0.5 text-xs text-ink-muted">
                    Chỉ áp dụng cho chat <code className="font-mono">TELEGRAM_CHAT_ID</code>. Chat tự liên kết dùng bộ lọc riêng ở trang Hồ sơ.
                  </p>
                </div>
                <div className="flex items-center justify-between gap-3 rounded-lg border border-border p-3.5 sm:max-w-md">
                  <div>
                    <label htmlFor="telegramNotifyResolvedToggle" className="block text-sm font-medium text-ink">
                      Báo khi sự cố phục hồi
                    </label>
                    <p className="text-xs text-ink-muted">Gửi tin nhắn khi cảnh báo chuyển sang trạng thái resolved.</p>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={telegramSettings.notify_resolved}
                    id="telegramNotifyResolvedToggle"
                    onClick={() => handleToggleTelegramField("notify_resolved")}
                    disabled={!canWriteTelegram || telegramSaving || telegramLoading}
                    className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                      telegramSettings.notify_resolved ? "bg-brand-600" : "bg-gray-300"
                    }`}
                  >
                    <span
                      className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
                        telegramSettings.notify_resolved ? "translate-x-6" : "translate-x-1"
                      }`}
                    />
                  </button>
                </div>

              <div>
                <p className="text-sm font-medium text-ink">Mức độ cảnh báo gửi chủ động</p>
                <p className="mt-0.5 text-xs text-ink-muted">Không chọn mục nào nghĩa là không gửi cảnh báo chủ động theo mức độ.</p>
                <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                  {TELEGRAM_SEVERITY_OPTIONS.map((opt) => {
                    const checked = telegramSettings.severities.includes(opt.value);
                    return (
                      <label
                        key={opt.value}
                        className={`flex items-center gap-2.5 rounded-lg border px-3 py-2.5 text-sm ${
                          canWriteTelegram ? "cursor-pointer hover:bg-surface-subtle" : "cursor-not-allowed opacity-70"
                        } ${checked ? "border-brand-600 bg-brand-50/40 text-ink" : "border-border text-ink-muted"}`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => handleToggleTelegramFilter("severities", opt.value)}
                          disabled={!canWriteTelegram || telegramSaving || telegramLoading}
                          className="h-4 w-4 rounded accent-brand-700"
                        />
                        <span>{opt.label}</span>
                      </label>
                    );
                  })}
                </div>
              </div>

              <div>
                <p className="text-sm font-medium text-ink">Luật cảnh báo gửi chủ động</p>
                <p className="mt-0.5 text-xs text-ink-muted">Bộ lọc chỉ áp dụng cho tin chủ động; bỏ chọn hết nghĩa là không gửi cảnh báo theo luật.</p>
                <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {TELEGRAM_RULE_OPTIONS.map((opt) => {
                    const checked = telegramSettings.rules.includes(opt.value);
                    return (
                      <label
                        key={opt.value}
                        className={`flex items-center gap-2.5 rounded-lg border px-3 py-2.5 text-sm ${
                          canWriteTelegram ? "cursor-pointer hover:bg-surface-subtle" : "cursor-not-allowed opacity-70"
                        } ${checked ? "border-brand-600 bg-brand-50/40 text-ink" : "border-border text-ink-muted"}`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => handleToggleTelegramFilter("rules", opt.value)}
                          disabled={!canWriteTelegram || telegramSaving || telegramLoading}
                          className="h-4 w-4 rounded accent-brand-700"
                        />
                        <span>{opt.label}</span>
                      </label>
                    );
                  })}
                </div>
              </div>
              </div>
              ) : telegramStatus ? (
                <div className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle p-3 text-xs text-ink-muted">
                  <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                  <span>
                    Chưa cấu hình nhóm vận hành (<code className="font-mono">TELEGRAM_CHAT_ID</code>) nên không có bộ lọc chung. Mỗi người chọn mức độ, loại cảnh báo và báo phục hồi cho chat của mình tại{" "}
                    <Link to="/profile" className="font-semibold text-brand-700 hover:underline">
                      trang Hồ sơ
                    </Link>.
                  </span>
                </div>
              ) : null}

              {telegramFeedback && (
                <div
                  role="alert"
                  className={`rounded-lg border px-3.5 py-2.5 text-sm ${
                    telegramFeedback.type === "error"
                      ? "border-red-200 bg-red-50 text-red-800"
                      : "border-emerald-200 bg-emerald-50 text-emerald-800"
                  }`}
                >
                  {telegramFeedback.message}
                </div>
              )}

              <div className="flex flex-col gap-2.5 pt-1 sm:flex-row sm:items-center">
                <Button
                  variant="primary"
                  onClick={handleSaveTelegramSettings}
                  disabled={!canWriteTelegram || telegramSaving || telegramLoading}
                  className="w-full sm:w-auto"
                >
                  <CheckCircle className="h-4 w-4" aria-hidden="true" />
                  {telegramSaving ? "Đang lưu..." : "Lưu cấu hình Telegram"}
                </Button>
                <Button
                  variant="secondary"
                  onClick={handleSendTelegramTest}
                  disabled={
                    !canWriteTelegram ||
                    telegramTesting ||
                    telegramLoading ||
                    telegramCooldownS > 0 ||
                    !telegramStatus?.ready_to_send_test
                  }
                  className="w-full sm:w-auto"
                >
                  <Send className="h-4 w-4" aria-hidden="true" />
                  {telegramTesting
                    ? "Đang gửi..."
                    : telegramCooldownS > 0
                      ? `Gửi thử (${telegramCooldownS}s)`
                      : "Gửi thử kết nối"}
                </Button>
              </div>
              {telegramTestHint && <p className="-mt-2 text-xs text-ink-muted">{telegramTestHint}</p>}
            </div>
          </Card>
      </div>

        <Modal
          isOpen={showMoistureModal}
          onClose={() => { setShowMoistureModal(false); setMoistureThresholds(originalMoistureThresholds); }}
          title="Thiết lập ngưỡng độ ẩm đất (Bơm tự động)"
        >
          <form onSubmit={(e) => { e.preventDefault(); handleSaveMoistureThreshold(); }} className="space-y-4">
            {['critical', 'low', 'optimal'].map(key => (
              <div key={key}>
                <label htmlFor={`moisture_${key}`} className="block text-sm font-medium text-ink mb-1">
                  Ngưỡng {key === 'critical' ? 'Nguy cấp' : key === 'low' ? 'Thấp' : 'Tối ưu'} (%):
                </label>
                <input
                  id={`moisture_${key}`}
                  type="number"
                  value={moistureThresholds[key]}
                  onChange={(e) => setMoistureThresholds(prev => ({...prev, [key]: parseFloat(e.target.value)}))}
                  className="w-full border border-border-control rounded-lg p-2"
                />
              </div>
            ))}
            <div className="flex justify-end gap-3 pt-3">
              <button type="button" onClick={() => {setShowMoistureModal(false); setMoistureThresholds(originalMoistureThresholds);}} className="px-4 py-2 bg-gray-200 text-ink rounded-md hover:bg-gray-300">Hủy</button>
              <button type="submit" disabled={isLoading} className="px-4 py-2 bg-brand-700 text-white font-semibold rounded-lg hover:bg-brand-800 disabled:opacity-50">{isLoading ? "Đang lưu..." : "Lưu ngưỡng"}</button>
            </div>
          </form>
        </Modal>

        <Modal isOpen={showLightModal} onClose={() => { setShowLightModal(false); setLightSensorThresholds(originalLightSensorThresholds); }} title="Thiết lập ngưỡng cảm biến ánh sáng (Đèn tự động)">
          <form onSubmit={(e) => { e.preventDefault(); handleSaveLightThreshold(); }} className="space-y-4">
            {(['min', 'max', 'optimal_min', 'optimal_max']).map(key => (
                <div key={key}>
                    <label htmlFor={`light_${key}`} className="block text-sm font-medium text-ink mb-1">Ngưỡng {key.replace('_', ' ')} (Lux):</label>
                    <input id={`light_${key}`} type="number" value={lightSensorThresholds[key]} onChange={(e) => setLightSensorThresholds(prev => ({...prev, [key]: parseFloat(e.target.value)}))} className="w-full border border-border-control rounded-lg p-2" />
                </div>
            ))}
             <div className="flex justify-end gap-3 pt-3">
                <button type="button" onClick={() => {setShowLightModal(false); setLightSensorThresholds(originalLightSensorThresholds);}} className="px-4 py-2 bg-gray-200 text-ink rounded-md hover:bg-gray-300">Hủy</button>
                <button type="submit" disabled={isLoading} className="px-4 py-2 bg-brand-700 text-white font-semibold rounded-lg hover:bg-brand-800 disabled:opacity-50">{isLoading ? "Đang lưu..." : "Lưu ngưỡng"}</button>
            </div>
          </form>
        </Modal>
    </div>
  );
};

export default ConfigDevice;