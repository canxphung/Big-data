// src/pages/Configdevice/ConfigDevice.jsx
import React, { useState, useEffect, useCallback } from "react";
import { Link } from "react-router-dom";
import PageHeader from "../../components/PageHeader";
import deviceControlService from "../../utils/deviceControlService"; // Updated service
import { Clock, Settings, Droplet, AlertTriangle, CheckCircle, RefreshCw, Info, Send, Bell, Lock } from "lucide-react";
import Modal from "../../components/Modal";
import { Card } from "../../components/ui/Card";
import Button from "../../components/ui/Button";
import StatusBadge from "../../components/ui/StatusBadge";
import { useAuth } from "../../contexts/authContextStore";
import { canWriteCore } from "../../utils/roles";
import { MOISTURE_KEYS, MOISTURE_LABELS, parseMoistureThresholds, thresholdDraft } from "../../utils/autoIrrigation";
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
  const { hasRole } = useAuth();
  // Cùng danh sách vai trò mà gateway cho ghi vào core (admin, manager).
  const canConfigureAuto = canWriteCore(hasRole);
  const canWriteTelegram = canManageTelegram(hasRole);
  const [isLoading, setIsLoading] = useState(true);
  const [notification, setNotification] = useState({ show: false, message: "", type: "success" });

  // --- Tưới tự động (bộ điều khiển cũ: chỉ điều khiển zone chính) ---
  const [autoEnabled, setAutoEnabled] = useState(false);
  const [autoZone, setAutoZone] = useState(null); // { greenhouse_id, zone_id } từ /control/status

  // Ngưỡng độ ẩm đất cho tưới tự động (/control/auto)
  const [moistureThresholds, setMoistureThresholds] = useState({ critical: 20, low: 30, optimal: 50 });
  const [moistureDraft, setMoistureDraft] = useState(null); // chuỗi đang nhập trong hộp thoại; null = đóng
  const [moistureError, setMoistureError] = useState(null);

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
      const statusRes = await deviceControlService.getIrrigationStatus();
      if (statusRes.success && statusRes.data) {
        const { autoIrrigation } = statusRes.data;
        setAutoEnabled(Boolean(autoIrrigation?.enabled));
        setAutoZone(autoIrrigation?.zone || null);
      } else {
        failCount++;
        showToast(statusRes.error || "Không thể tải trạng thái tưới tự động.", "error");
      }

      const autoConfigRes = await deviceControlService.getAutoIrrigationConfig(); // GET /control/auto
      if (autoConfigRes.success && autoConfigRes.data?.moisture_thresholds) {
        setMoistureThresholds(autoConfigRes.data.moisture_thresholds);
      } else {
         failCount++;
         showToast(autoConfigRes.error || "Không thể tải cấu hình tưới tự động.", "error");
      }

      if (failCount === 0) showToast("Tải cấu hình thành công!", "success")

    } catch (error) {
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

  // --- TƯỚI TỰ ĐỘNG ---
  const handleToggleAutoIrrigation = async () => {
    if (!canConfigureAuto) {
      showToast("Chỉ quản trị viên hoặc quản lý mới bật/tắt được tưới tự động.", "error");
      return;
    }
    const next = !autoEnabled;
    setIsLoading(true);
    const result = await deviceControlService.setAutoIrrigation(next);
    setIsLoading(false);
    if (result.success) {
      setAutoEnabled(next);
      showToast(`Đã ${next ? "bật" : "tắt"} tưới tự động.`, "success");
    } else {
      showToast(`Lỗi ${next ? "bật" : "tắt"} tưới tự động: ${result.error}`, "error");
    }
  };

  // --- SAVE THRESHOLDS ---
  const openMoistureModal = () => {
    setMoistureError(null);
    setMoistureDraft(thresholdDraft(moistureThresholds));
  };

  const closeMoistureModal = () => {
    setMoistureDraft(null);
    setMoistureError(null);
  };

  const handleSaveMoistureThreshold = async () => {
    if (!canConfigureAuto) {
      showToast("Chỉ quản trị viên hoặc quản lý mới đổi được ngưỡng.", "error");
      return;
    }
    const { value, error } = parseMoistureThresholds(moistureDraft);
    if (error) {
      setMoistureError(error);
      return;
    }
    setIsLoading(true);
    // Chỉ gửi ngưỡng: backend gộp vào cấu hình hiện có, không ghi đè trạng thái bật/tắt.
    const result = await deviceControlService.updateAutoIrrigationConfig({ moisture_thresholds: value });
    setIsLoading(false);
    if (result.success) {
      setMoistureThresholds(result.data?.config?.moisture_thresholds || value);
      showToast("Lưu ngưỡng độ ẩm đất thành công!", "success");
      closeMoistureModal();
    } else {
      setMoistureError(result.error || "Không lưu được ngưỡng độ ẩm.");
    }
  };
  
  // Logic auto control đã được loại bỏ vì giả định backend xử lý dựa trên config enabled/disabled.

  if (isLoading && autoZone === null) {
    return (
      <div className="flex flex-col items-center justify-center py-16" role="status" aria-live="polite">
        <div className="h-10 w-10 animate-spin rounded-full border-2 border-border border-t-brand-700" />
        <p className="mt-4 text-base text-ink-muted">Đang tải cấu hình...</p>
      </div>
    );
  }

  const zoneText = autoZone ? `${autoZone.greenhouse_id} / ${autoZone.zone_id}` : "zone chính";
  const zoneLink = autoZone ? `/zones/${autoZone.greenhouse_id}/${autoZone.zone_id}` : "/bigdata";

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
            description="Tưới tự động theo độ ẩm đất và thông báo Telegram."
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
          

          <Card>
            <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
              <div className="flex items-start gap-3">
                <div className="rounded-full bg-brand-100 p-2.5 text-brand-700 shrink-0">
                  <Droplet className="h-5 w-5" aria-hidden="true" />
                </div>
                <div className="min-w-0">
                  <h2 className="text-lg font-semibold text-ink sm:text-xl">Tưới tự động theo độ ẩm đất</h2>
                  <p className="mt-0.5 text-sm text-ink-muted">
                    Chỉ áp dụng cho zone <strong className="text-ink">{zoneText}</strong>. Bật/tắt bơm thủ công ở{" "}
                    <Link to={zoneLink} className="font-semibold text-brand-700 hover:underline">trang chi tiết zone</Link>;
                    đặt lịch cho từng zone ở{" "}
                    <Link to="/schedule" className="font-semibold text-brand-700 hover:underline">Lịch tưới</Link>.
                  </p>
                </div>
              </div>
              <StatusBadge status={autoEnabled ? "normal" : "unknown"} label={autoEnabled ? "Đang bật" : "Đang tắt"} />
            </div>

            <div className="mt-4 flex flex-col gap-3 rounded-lg border border-border bg-surface-subtle p-4 sm:flex-row sm:items-center sm:justify-between">
              <p className="text-sm text-ink-muted tabular-nums">
                Ngưỡng độ ẩm: Nguy cấp <strong className="text-ink">{moistureThresholds.critical}%</strong>, Thấp{" "}
                <strong className="text-ink">{moistureThresholds.low}%</strong>, Tối ưu{" "}
                <strong className="text-ink">{moistureThresholds.optimal}%</strong>
              </p>
              {canConfigureAuto && (
                <Button variant="secondary" size="sm" onClick={openMoistureModal} disabled={isLoading}>
                  <Settings className="h-3.5 w-3.5" aria-hidden="true" />
                  Thay đổi ngưỡng
                </Button>
              )}
            </div>

            {canConfigureAuto ? (
              <div className="flex items-center justify-between mt-4 pt-4 border-t border-border">
                <label htmlFor="autoIrrigationToggle" className="text-sm font-medium text-ink">Bật tưới tự động</label>
                <button
                  type="button"
                  role="switch"
                  aria-checked={autoEnabled}
                  id="autoIrrigationToggle"
                  onClick={handleToggleAutoIrrigation}
                  disabled={isLoading}
                  className={`relative inline-flex items-center h-6 rounded-full w-11 transition-colors duration-200 ease-in-out
                              disabled:opacity-70 ${autoEnabled ? 'bg-brand-600' : 'bg-gray-300'}`}
                >
                  <span className={`inline-block w-4 h-4 transform bg-white rounded-full transition-transform duration-200 ease-in-out
                                  ${autoEnabled ? 'translate-x-6' : 'translate-x-1'}`} />
                </button>
              </div>
            ) : (
              <p className="mt-4 flex items-center gap-2 border-t border-border pt-4 text-sm text-ink-muted">
                <Lock className="h-4 w-4 shrink-0" aria-hidden="true" />
                Chỉ quản trị viên hoặc quản lý mới đổi được ngưỡng và bật/tắt tưới tự động.
              </p>
            )}
          </Card>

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
          isOpen={moistureDraft !== null}
          onClose={closeMoistureModal}
          title="Thiết lập ngưỡng độ ẩm đất (tưới tự động)"
        >
          <form onSubmit={(e) => { e.preventDefault(); handleSaveMoistureThreshold(); }} className="space-y-4" noValidate>
            <p className="text-sm text-ink-muted">Giá trị từ 0 đến 100%, theo thứ tự Nguy cấp &lt; Thấp &lt; Tối ưu.</p>
            {MOISTURE_KEYS.map(key => (
              <div key={key}>
                <label htmlFor={`moisture_${key}`} className="block text-sm font-medium text-ink mb-1">
                  Ngưỡng {MOISTURE_LABELS[key]} (%):
                </label>
                <input
                  id={`moisture_${key}`}
                  type="number"
                  inputMode="decimal"
                  min={0}
                  max={100}
                  step="any"
                  value={moistureDraft?.[key] ?? ""}
                  onChange={(e) => {
                    const next = e.target.value;
                    setMoistureDraft(prev => ({ ...prev, [key]: next }));
                    setMoistureError(null);
                  }}
                  aria-invalid={Boolean(moistureError)}
                  className="w-full border border-border-control rounded-lg p-2 tabular-nums"
                />
              </div>
            ))}
            {moistureError && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800">
                {moistureError}
              </div>
            )}
            <div className="flex justify-end gap-3 pt-3">
              <button type="button" onClick={closeMoistureModal} className="px-4 py-2 bg-gray-200 text-ink rounded-md hover:bg-gray-300">Hủy</button>
              <button type="submit" disabled={isLoading} className="px-4 py-2 bg-brand-700 text-white font-semibold rounded-lg hover:bg-brand-800 disabled:opacity-50">{isLoading ? "Đang lưu..." : "Lưu ngưỡng"}</button>
            </div>
          </form>
        </Modal>

    </div>
  );
};

export default ConfigDevice;