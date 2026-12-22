// src/pages/AI/AIChat.jsx
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertTriangle,
  Bot,
  CheckCircle,
  Clock,
  Droplet,
  Info,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldAlert,
  Sparkles,
  Thermometer,
  User2,
  Waves,
} from "lucide-react";
import PageHeader from "../../components/PageHeader";
import Button from "../../components/ui/Button";
import { Card } from "../../components/ui/Card";
import { Field, Select } from "../../components/ui/Field";
import { ErrorState, StaleBanner } from "../../components/ui/StateBlocks";
import NotificationToast from "../../components/NotificationToast";
import { useAuth } from "../../contexts/authContextStore";
import aiChatService, {
  DEFAULT_GREENHOUSES,
  DEFAULT_GREENHOUSE_ID,
  DEFAULT_ZONE_ID,
  FALLBACK_SENSORS,
} from "../../utils/aiChatService";

const QUICK_REPLIES = [
  "Tình trạng 10 cảm biến của zone này?",
  "So sánh 4 zone trong nhà kính hiện tại",
  "Độ pH, EC đất và CO2 đang thế nào?",
  "Kiểm tra mực nước bồn và cảnh báo đang mở",
  "Tạo khuyến nghị tưới cho zone này",
];

function fmtVal(value, unit = "", digits = 1) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) {
    return "—";
  }
  const formatted = Number(value).toLocaleString("vi-VN", { maximumFractionDigits: digits });
  return unit ? `${formatted} ${unit}` : formatted;
}

function sourceBadge(source) {
  const normalized = String(source || "").toLowerCase();
  if (normalized.includes("gemini") || normalized.includes("llm")) {
    return {
      label: "Gemini AI",
      className: "border-accent-100 bg-accent-50 text-accent-700",
    };
  }
  if (normalized === "fallback") {
    return {
      label: "Phản hồi dự phòng",
      className: "border-status-warning-border bg-status-warning-bg text-status-warning-text",
    };
  }
  return {
    label: "Mô hình cục bộ",
    className: "border-border bg-surface text-ink-muted",
  };
}

function advisoryStyle(severity) {
  if (severity === "critical") {
    return {
      box: "border-status-critical-border bg-status-critical-bg text-status-critical-text",
      icon: ShieldAlert,
    };
  }
  if (severity === "warning") {
    return {
      box: "border-status-warning-border bg-status-warning-bg text-status-warning-text",
      icon: AlertTriangle,
    };
  }
  return {
    box: "border-accent-100 bg-accent-50 text-accent-700",
    icon: Info,
  };
}

function pumpStatusText(pump) {
  if (!pump || !pump.state) return "—";
  const stateLabel = pump.state === "on" ? "Đang bật" : "Đang tắt";
  if (!pump.mode) return stateLabel;
  const modeLabel = pump.mode === "local" ? "Tự tưới" : "Core";
  return `${stateLabel} (${modeLabel})`;
}

const AIChat = () => {
  const { currentUser } = useAuth();
  const [catalog, setCatalog] = useState(null);
  const [zonesData, setZonesData] = useState({ greenhouses: DEFAULT_GREENHOUSES });
  const [selectedGh, setSelectedGh] = useState(DEFAULT_GREENHOUSE_ID);
  const [selectedZone, setSelectedZone] = useState(DEFAULT_ZONE_ID);

  const [sensorSnapshot, setSensorSnapshot] = useState(null);
  const [sensorLoading, setSensorLoading] = useState(true);
  const [sensorError, setSensorError] = useState("");

  const [message, setMessage] = useState("");
  const [chatHistory, setChatHistory] = useState([]);
  const [isSending, setIsSending] = useState(false);
  const [showSuggestions, setShowSuggestions] = useState(true);
  const [notification, setNotification] = useState({ show: false, message: "", type: "success" });

  const chatEndRef = useRef(null);
  const snapshotAbortRef = useRef(null);
  const chatAbortRef = useRef(null);

  const showToast = useCallback((msg, type = "success") => {
    setNotification({
      show: true,
      message: msg,
      type,
      onClose: () => setNotification((prev) => ({ ...prev, show: false })),
    });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      aiChatService.getCatalog({ signal: controller.signal }),
      aiChatService.getZones({ signal: controller.signal }),
    ]).then(([catRes, zonesRes]) => {
      if (catRes?.data) setCatalog(catRes.data);
      if (zonesRes?.data?.greenhouses?.length) {
        setZonesData(zonesRes.data);
        const firstGh = zonesRes.data.greenhouses[0];
        setSelectedGh((prev) =>
          zonesRes.data.greenhouses.some((g) => g.greenhouse_id === prev)
            ? prev
            : firstGh.greenhouse_id
        );
      }
    });
    return () => controller.abort();
  }, []);

  const greenhouses = useMemo(
    () => (zonesData?.greenhouses?.length ? zonesData.greenhouses : DEFAULT_GREENHOUSES),
    [zonesData]
  );

  const currentGreenhouse = useMemo(
    () => greenhouses.find((g) => g.greenhouse_id === selectedGh) || greenhouses[0],
    [greenhouses, selectedGh]
  );

  const availableZones = useMemo(
    () => currentGreenhouse?.zones || [],
    [currentGreenhouse]
  );

  useEffect(() => {
    if (availableZones.length > 0 && !availableZones.some((z) => z.zone_id === selectedZone)) {
      setSelectedZone(availableZones[0].zone_id);
    }
  }, [availableZones, selectedZone]);

  const sensorLabelMap = useMemo(() => {
    const list = catalog?.sensors?.length ? catalog.sensors : FALLBACK_SENSORS;
    return Object.fromEntries(list.map((s) => [s.sensor_type, s]));
  }, [catalog]);

  const loadZoneSummary = useCallback(async (gh, zone) => {
    snapshotAbortRef.current?.abort();
    const controller = new AbortController();
    snapshotAbortRef.current = controller;

    setSensorLoading(true);
    setSensorError("");
    const result = await aiChatService.getCurrentSensors({ gh, zone, signal: controller.signal });
    if (result.canceled || controller.signal.aborted) return;

    if (result.success) {
      setSensorSnapshot(result.data);
      setSensorError("");
    } else {
      setSensorSnapshot(null);
      setSensorError(result.error || "Không tải được trạng thái cảm biến của zone.");
    }
    setSensorLoading(false);
  }, []);

  useEffect(() => {
    loadZoneSummary(selectedGh, selectedZone);
    return () => snapshotAbortRef.current?.abort();
  }, [selectedGh, selectedZone, loadZoneSummary]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [chatHistory, isSending]);

  useEffect(() => () => chatAbortRef.current?.abort(), []);

  const handleSendMessage = async (e, quickReplyText = null) => {
    if (e) e.preventDefault();
    const textToSend = (quickReplyText ?? message).trim();
    if (!textToSend || isSending) return;

    const userMsg = {
      id: `u_${Date.now()}`,
      sender: "user",
      text: textToSend,
      greenhouse_id: selectedGh,
      zone_id: selectedZone,
      timestamp: new Date().toISOString(),
    };
    setChatHistory((prev) => [...prev, userMsg]);
    if (!quickReplyText) setMessage("");
    setShowSuggestions(false);
    setIsSending(true);

    chatAbortRef.current?.abort();
    const controller = new AbortController();
    chatAbortRef.current = controller;

    try {
      const result = await aiChatService.sendMessage(textToSend, {
        greenhouseId: selectedGh,
        zoneId: selectedZone,
        userId: currentUser?.id ?? null,
        signal: controller.signal,
      });
      if (result.canceled) return;

      if (result.success && result.response) {
        setChatHistory((prev) => [
          ...prev,
          {
            id: `ai_${Date.now()}`,
            sender: "ai",
            text: result.response.text,
            intent: result.response.intent,
            greenhouse_id: result.response.greenhouse_id || selectedGh,
            zone_id: result.response.zone_id || selectedZone,
            advisories: result.response.advisories || [],
            actions_taken: result.response.actions_taken || [],
            recommendation_id: result.response.recommendation_id ?? null,
            source: result.response.source || "local",
            timestamp: result.response.timestamp || new Date().toISOString(),
          },
        ]);
      } else {
        const errorMsg = result.error || "AI không phản hồi hoặc gặp sự cố.";
        setChatHistory((prev) => [
          ...prev,
          {
            id: `err_${Date.now()}`,
            sender: "ai",
            isError: true,
            text: result.response?.text || errorMsg,
            greenhouse_id: selectedGh,
            zone_id: selectedZone,
            source: "fallback",
            timestamp: new Date().toISOString(),
          },
        ]);
        showToast(errorMsg, "error");
      }
    } finally {
      if (!controller.signal.aborted) {
        setIsSending(false);
      }
    }
  };

  const handleResetChat = () => {
    chatAbortRef.current?.abort();
    aiChatService.resetSession();
    setChatHistory([]);
    setMessage("");
    setIsSending(false);
    setShowSuggestions(true);
    showToast("Đã làm mới cuộc trò chuyện.", "info");
  };

  const selectedZoneMeta = availableZones.find((z) => z.zone_id === selectedZone);
  const readings = sensorSnapshot?.readings || {};
  const soilMoisture = readings.soil_moisture;
  const temperature = readings.temperature;
  const waterLevel = readings.water_level || currentGreenhouse?.water_level || null;
  const pump = sensorSnapshot?.pump || (selectedZoneMeta
    ? { state: selectedZoneMeta.pump_state, mode: selectedZoneMeta.pump_mode }
    : null);
  const activeAlerts = sensorSnapshot?.active_alerts || [];

  const anyStale = Boolean(
    selectedZoneMeta?.is_stale
    || soilMoisture?.is_stale
    || temperature?.is_stale
    || waterLevel?.is_stale
  );

  return (
    <div className="space-y-4">
      {notification.show && notification.onClose && (
        <NotificationToast
          message={notification.message}
          type={notification.type}
          onClose={notification.onClose}
        />
      )}

      <PageHeader
        title="Trợ lý AI nhà kính"
        icon={Bot}
        description="Tra cứu trực tiếp 10 cảm biến trên 12 zone (gh01–gh03 × z1–z4) và gợi ý tưới thông minh."
        actions={(
          <Button type="button" variant="secondary" onClick={handleResetChat} aria-label="Làm mới cuộc trò chuyện">
            <RotateCcw size={15} aria-hidden="true" />
            <span>Làm mới chat</span>
          </Button>
        )}
      />

      {/* Thanh ngữ cảnh nhà kính / zone + tóm tắt thực */}
      <Card className="space-y-3">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 sm:w-auto sm:min-w-[340px]">
            <Field id="chat-gh-select" label="Nhà kính">
              <Select
                id="chat-gh-select"
                value={selectedGh}
                onChange={(e) => setSelectedGh(e.target.value)}
              >
                {greenhouses.map((g) => (
                  <option key={g.greenhouse_id} value={g.greenhouse_id}>
                    {g.greenhouse_id.toUpperCase()} ({g.zones?.length || 0} zone)
                  </option>
                ))}
              </Select>
            </Field>
            <Field id="chat-zone-select" label="Zone">
              <Select
                id="chat-zone-select"
                value={selectedZone}
                onChange={(e) => setSelectedZone(e.target.value)}
              >
                {availableZones.map((z) => (
                  <option key={z.zone_id} value={z.zone_id}>
                    {z.zone_id.toUpperCase()} {z.is_stale ? "(Dữ liệu cũ)" : ""}
                  </option>
                ))}
              </Select>
            </Field>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-semibold ${
                sensorLoading
                  ? "border-border bg-surface-muted text-ink-muted"
                  : sensorError
                    ? "border-status-critical-border bg-status-critical-bg text-status-critical-text"
                    : anyStale
                      ? "border-status-stale-border bg-status-stale-bg text-status-stale-text"
                      : "border-status-ok-border bg-status-ok-bg text-status-ok-text"
              }`}
            >
              {anyStale ? <Clock size={13} aria-hidden="true" /> : <CheckCircle size={13} aria-hidden="true" />}
              <span>
                {sensorLoading
                  ? "Đang đồng bộ..."
                  : sensorError
                    ? "Lỗi tải cảm biến"
                    : anyStale
                      ? "Dữ liệu cũ (Stale)"
                      : "Trực tuyến"}
              </span>
            </span>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => loadZoneSummary(selectedGh, selectedZone)}
              disabled={sensorLoading}
              aria-label="Cập nhật trạng thái cảm biến"
            >
              <RefreshCw size={14} className={sensorLoading ? "animate-spin" : ""} aria-hidden="true" />
              <span>Làm mới dữ liệu</span>
            </Button>
          </div>
        </div>

        {sensorError ? (
          <ErrorState
            message={sensorError}
            onRetry={() => loadZoneSummary(selectedGh, selectedZone)}
          />
        ) : (
          <>
            {anyStale && (
              <StaleBanner message={`Một số chỉ số của ${selectedGh}/${selectedZone} chưa cập nhật gần đây.`} />
            )}
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
              <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2">
                <p className="flex items-center gap-1 text-[11px] font-semibold text-ink-muted">
                  <Droplet size={12} className="text-brand-700" aria-hidden="true" />
                  Độ ẩm đất
                </p>
                <p className="mt-0.5 text-base font-bold tabular-nums text-ink">
                  {fmtVal(soilMoisture?.value, soilMoisture?.unit || "%", 1)}
                </p>
              </div>
              <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2">
                <p className="flex items-center gap-1 text-[11px] font-semibold text-ink-muted">
                  <Thermometer size={12} className="text-brand-700" aria-hidden="true" />
                  Nhiệt độ KK
                </p>
                <p className="mt-0.5 text-base font-bold tabular-nums text-ink">
                  {fmtVal(temperature?.value, temperature?.unit || "°C", 1)}
                </p>
              </div>
              <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2">
                <p className="flex items-center gap-1 text-[11px] font-semibold text-ink-muted">
                  <Waves size={12} className="text-accent-700" aria-hidden="true" />
                  Bồn nước (Cả nhà kính)
                </p>
                <p className="mt-0.5 text-base font-bold tabular-nums text-ink">
                  {fmtVal(waterLevel?.value, waterLevel?.unit || "%", 0)}
                </p>
              </div>
              <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2">
                <p className="text-[11px] font-semibold text-ink-muted">Trạng thái bơm</p>
                <p className="mt-0.5 text-sm font-semibold text-ink">
                  {pumpStatusText(pump)}
                </p>
              </div>
              <div className="col-span-2 rounded-lg border border-border bg-surface-subtle px-3 py-2 sm:col-span-1">
                <p className="text-[11px] font-semibold text-ink-muted">Cảnh báo đang mở</p>
                <p
                  className={`mt-0.5 text-base font-bold tabular-nums ${
                    activeAlerts.some((a) => a.severity === "critical")
                      ? "text-status-critical-text"
                      : activeAlerts.length > 0
                        ? "text-status-warning-text"
                        : "text-ink"
                  }`}
                >
                  {sensorSnapshot ? activeAlerts.length : "—"}
                </p>
              </div>
            </div>
          </>
        )}
      </Card>

      {/* Khung hội thoại */}
      <div className="mx-auto flex h-[calc(100vh-330px)] min-h-[420px] max-w-4xl flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-sm">
        <div className="flex-1 space-y-4 overflow-y-auto p-4 scroll-smooth">
          {chatHistory.length === 0 && (
            <div className="mx-auto mt-8 max-w-md px-4 text-center text-ink-muted">
              <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-brand-50 text-brand-700">
                <Bot size={26} aria-hidden="true" />
              </div>
              <p className="text-base font-semibold text-ink">
                Xin chào! Đang chọn ngữ cảnh {selectedGh.toUpperCase()} / {selectedZone.toUpperCase()}
              </p>
              <p className="mt-1 text-xs text-ink-subtle">
                Bạn có thể hỏi trực tiếp về 10 cảm biến, so sánh 4 zone hoặc yêu cầu tạo khuyến nghị tưới.
              </p>
            </div>
          )}

          {chatHistory.map((msg) => {
            const isUser = msg.sender === "user";
            const srcBadge = !isUser ? sourceBadge(msg.source) : null;
            return (
              <div key={msg.id} className={`flex flex-col ${isUser ? "items-end" : "items-start"}`}>
                <div
                  className={`flex max-w-[92%] items-start gap-2 sm:max-w-[78%] ${
                    isUser ? "flex-row-reverse" : ""
                  }`}
                >
                  <div
                    className={`mt-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-white ${
                      isUser ? "bg-brand-700" : "bg-accent-700"
                    }`}
                  >
                    {isUser ? <User2 size={16} aria-hidden="true" /> : <Bot size={16} aria-hidden="true" />}
                  </div>

                  <div
                    className={`rounded-xl border px-3.5 py-2.5 ${
                      isUser
                        ? "rounded-br-none border-brand-700 bg-brand-700 text-white"
                        : msg.isError
                          ? "rounded-bl-none border-status-critical-border bg-status-critical-bg text-status-critical-text"
                          : "rounded-bl-none border-border bg-surface-muted text-ink"
                    }`}
                  >
                    {!isUser && (
                      <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
                        <span className="rounded-md border border-border bg-surface px-2 py-0.5 text-[11px] font-semibold text-ink">
                          {(msg.greenhouse_id || selectedGh).toUpperCase()} / {(msg.zone_id || selectedZone).toUpperCase()}
                        </span>
                        {srcBadge && (
                          <span className={`rounded-md border px-2 py-0.5 text-[11px] font-medium ${srcBadge.className}`}>
                            {srcBadge.label}
                          </span>
                        )}
                        {msg.intent && msg.intent !== "unknown" && msg.intent !== "fallback_error" && (
                          <span className="text-[11px] text-ink-subtle">#{msg.intent}</span>
                        )}
                      </div>
                    )}

                    <p className="whitespace-pre-wrap text-sm leading-relaxed">{msg.text}</p>

                    {!isUser && Array.isArray(msg.advisories) && msg.advisories.length > 0 && (
                      <div className="mt-2.5 space-y-1.5 border-t border-border pt-2">
                        <p className="text-xs font-semibold text-ink">Cảnh báo & lưu ý nông học:</p>
                        {msg.advisories.map((adv, idx) => {
                          const style = advisoryStyle(adv.severity);
                          const AdvIcon = style.icon;
                          const sensorLabel = sensorLabelMap[adv.sensor_type]?.label || adv.sensor_type;
                          return (
                            <div
                              key={`${adv.sensor_type || "adv"}_${idx}`}
                              className={`flex items-start gap-2 rounded-lg border px-2.5 py-1.5 text-xs ${style.box}`}
                            >
                              <AdvIcon size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
                              <div>
                                {sensorLabel && <span className="font-semibold">{sensorLabel}: </span>}
                                <span>{adv.message}</span>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}

                    {!isUser && Array.isArray(msg.actions_taken) && msg.actions_taken.length > 0 && (
                      <div className="mt-2 border-t border-border pt-2 text-xs text-ink-muted">
                        <p className="font-semibold text-ink">Hành động đã thực hiện:</p>
                        <ul className="mt-0.5 list-inside list-disc space-y-0.5">
                          {msg.actions_taken.map((action, idx) => (
                            <li key={idx}>{action}</li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {!isUser && msg.recommendation_id && (
                      <div className="mt-2 pt-1">
                        <Link
                          to="/ai-recommendations"
                          className="inline-flex items-center gap-1 text-xs font-semibold text-brand-700 hover:underline"
                        >
                          <Sparkles size={13} aria-hidden="true" />
                          <span>Xem khuyến nghị #{msg.recommendation_id}</span>
                        </Link>
                      </div>
                    )}
                  </div>
                </div>
                <p className={`mt-1 text-[11px] text-ink-subtle ${isUser ? "mr-10" : "ml-10"}`}>
                  {new Date(msg.timestamp).toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" })}
                </p>
              </div>
            );
          })}

          {isSending && (
            <div className="flex items-start">
              <div className="flex items-center gap-2 rounded-xl border border-border bg-surface-muted px-3.5 py-2 text-sm text-ink-muted animate-pulse">
                <Bot size={16} className="text-brand-700" aria-hidden="true" />
                <span>AI đang phân tích dữ liệu {selectedGh}/{selectedZone}...</span>
              </div>
            </div>
          )}
          <div ref={chatEndRef} />
        </div>

        {/* Gợi ý nhanh */}
        {showSuggestions && !isSending && (
          <div className="flex flex-wrap gap-1.5 border-t border-border bg-surface-subtle px-3 py-2.5">
            {QUICK_REPLIES.map((reply) => (
              <button
                key={reply}
                type="button"
                onClick={() => handleSendMessage(null, reply)}
                className="rounded-full border border-brand-200 bg-brand-50 px-3 py-1 text-xs font-medium text-brand-700 transition-colors hover:bg-brand-100"
              >
                {reply}
              </button>
            ))}
          </div>
        )}

        {/* Thanh nhập tin nhắn */}
        <form onSubmit={handleSendMessage} className="flex items-center gap-2 border-t border-border bg-surface p-3">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setShowSuggestions((v) => !v)}
            aria-expanded={showSuggestions}
            title="Ẩn/hiện câu hỏi gợi ý"
            className="shrink-0"
          >
            <Sparkles size={15} aria-hidden="true" />
            <span className="hidden sm:inline">Gợi ý</span>
          </Button>
          <input
            type="text"
            value={message}
            onChange={(e) => setMessage(e.target.value)}
            aria-label="Nhập tin nhắn cho trợ lý AI"
            placeholder={`Hỏi AI về ${selectedGh.toUpperCase()} / ${selectedZone.toUpperCase()}...`}
            className="min-w-0 flex-1 rounded-lg border border-border-control bg-surface px-3 py-2 text-sm text-ink placeholder:text-ink-subtle"
            disabled={isSending}
          />
          <Button
            type="submit"
            variant="primary"
            aria-label="Gửi tin nhắn"
            disabled={isSending || !message.trim()}
            className="shrink-0"
          >
            <Send size={16} aria-hidden="true" />
            <span className="hidden sm:inline">Gửi</span>
          </Button>
        </form>
      </div>
    </div>
  );
};

export default AIChat;
