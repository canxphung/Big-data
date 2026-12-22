// src/pages/AI/AIRecommendations.jsx
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  CalendarCheck,
  CheckCircle,
  Clock4,
  Droplet,
  History,
  Info,
  Lightbulb,
  ListChecks,
  Lock,
  RefreshCw,
  Send,
  ShieldAlert,
  Sparkles,
  Waves,
} from "lucide-react";
import PageHeader from "../../components/PageHeader";
import Button from "../../components/ui/Button";
import { Card, StatCard } from "../../components/ui/Card";
import { Field, Select } from "../../components/ui/Field";
import { EmptyState, ErrorState } from "../../components/ui/StateBlocks";
import Tabs from "../../components/ui/Tabs";
import NotificationToast from "../../components/NotificationToast";
import { useAuth } from "../../contexts/authContextStore";
import {
  DEFAULT_GREENHOUSES,
  DEFAULT_GREENHOUSE_ID,
  DEFAULT_PLANT_PROFILES,
  DEFAULT_ZONE_ID,
  FALLBACK_SENSORS,
  buildPlantProfileOptions,
} from "../../utils/aiChatService";
import aiRecommendationsService from "../../utils/aiRecommendationsService";

const DAYS_OF_WEEK = [
  { value: "monday", label: "Thứ hai" },
  { value: "tuesday", label: "Thứ ba" },
  { value: "wednesday", label: "Thứ tư" },
  { value: "thursday", label: "Thứ năm" },
  { value: "friday", label: "Thứ sáu" },
  { value: "saturday", label: "Thứ bảy" },
  { value: "sunday", label: "Chủ nhật" },
];

const BLOCKED_REASON_LABELS = {
  water_tank_critical_low: "Khóa an toàn: Mực nước bồn chứa đang ở mức nguy hiểm (< 15%). Hệ thống tự động chặn lệnh tưới để bảo vệ máy bơm.",
  pump_leak_detected: "Khóa an toàn: Phát hiện nghi ngờ rò rỉ đường ống khi bơm tắt. Vui lòng kiểm tra đường ống trước khi tưới.",
  pump_already_running: "Bơm đang hoạt động ở zone này.",
};

function fmtNum(val, suffix = "", digits = 1) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const text = Number(val).toLocaleString("vi-VN", { maximumFractionDigits: digits });
  return suffix ? `${text} ${suffix}` : text;
}

function fmtPercent(ratioOrPct) {
  if (ratioOrPct === null || ratioOrPct === undefined || Number.isNaN(Number(ratioOrPct))) return "—";
  const num = Number(ratioOrPct);
  const pct = num <= 1 ? num * 100 : num;
  return `${pct.toLocaleString("vi-VN", { maximumFractionDigits: 0 })}%`;
}

function getBlockedReasonText(reason) {
  if (!reason) return "";
  return BLOCKED_REASON_LABELS[reason] || `Khóa an toàn đang kích hoạt (${reason}).`;
}

function getStatusBadge(status, sentToCore, blockedReason) {
  if (blockedReason) {
    return {
      label: "Bị khóa an toàn",
      className: "border-status-critical-border bg-status-critical-bg text-status-critical-text",
      icon: Lock,
    };
  }
  if (sentToCore || status === "sent_to_core" || status === "queued") {
    return {
      label: status === "queued" ? "Đã xếp hàng Core" : "Đã gửi Core",
      className: "border-brand-200 bg-brand-50 text-brand-700",
      icon: Send,
    };
  }
  switch (status) {
    case "applied":
    case "completed":
      return {
        label: "Đã hoàn thành",
        className: "border-status-ok-border bg-status-ok-bg text-status-ok-text",
        icon: CheckCircle,
      };
    case "rejected_by_core":
    case "failed":
      return {
        label: "Thất bại / Từ chối",
        className: "border-status-critical-border bg-status-critical-bg text-status-critical-text",
        icon: AlertTriangle,
      };
    case "created":
    case "pending":
    case "pending_approval":
      return {
        label: "Mới tạo",
        className: "border-accent-100 bg-accent-50 text-accent-700",
        icon: Clock4,
      };
    default:
      return {
        label: status || "Không rõ",
        className: "border-border bg-surface-muted text-ink-muted",
        icon: ListChecks,
      };
  }
}

function advisoryClasses(severity) {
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

const AdvisoryList = ({ advisories, sensorMap }) => {
  if (!Array.isArray(advisories) || advisories.length === 0) return null;
  return (
    <div className="space-y-2">
      <p className="text-xs font-semibold text-ink">Cảnh báo & khuyến cáo nông học:</p>
      <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
        {advisories.map((adv, idx) => {
          const style = advisoryClasses(adv.severity);
          const Icon = style.icon;
          const sensorLabel = sensorMap[adv.sensor_type]?.label || adv.sensor_type;
          return (
            <div
              key={`${adv.sensor_type || "adv"}_${idx}`}
              className={`flex items-start gap-2 rounded-lg border px-3 py-2 text-xs ${style.box}`}
            >
              <Icon size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
              <div>
                {sensorLabel && <span className="font-semibold">{sensorLabel}: </span>}
                <span>{adv.message}</span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};

const RecommendationResultPanel = ({
  recommendation,
  sensorMap,
  plantLabelMap,
  canSendToCore,
  sendingId,
  onSendToCore,
}) => {
  if (!recommendation) return null;

  const badge = getStatusBadge(
    recommendation.status,
    recommendation.sent_to_core,
    recommendation.blocked_reason
  );
  const StatusIcon = badge.icon;
  const savings = recommendation.water_savings;
  const isSending = sendingId === recommendation.id;
  const canClickSend = Boolean(
    recommendation.id
    && !recommendation.sent_to_core
    && !recommendation.blocked_reason
    && recommendation.should_irrigate
    && canSendToCore
  );

  return (
    <Card className="space-y-4 border-brand-200">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-bold text-ink sm:text-lg">
              Kết quả phân tích khuyến nghị
            </h2>
            <span className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-semibold ${badge.className}`}>
              <StatusIcon size={13} aria-hidden="true" />
              <span>{badge.label}</span>
            </span>
          </div>
          <p className="mt-1 text-xs text-ink-subtle">
            Mã: <span className="font-mono text-ink">{recommendation.id || "—"}</span>
            {" · "}
            Phạm vi: <strong className="text-ink">{(recommendation.greenhouse_id || "—").toUpperCase()} / {recommendation.zone_id === "all" ? "Tất cả 4 zone" : (recommendation.zone_id || "—").toUpperCase()}</strong>
            {recommendation.plant_types?.length > 0 && (
              <>
                {" · "}
                Cây trồng: <strong className="text-ink">{recommendation.plant_types.map((p) => plantLabelMap[p] || p).join(", ")}</strong>
              </>
            )}
          </p>
        </div>

        <div className="flex flex-col items-stretch gap-1.5 sm:items-end">
          {recommendation.sent_to_core ? (
            <div className="rounded-lg border border-brand-200 bg-brand-50 px-3 py-1.5 text-xs font-semibold text-brand-700">
              Đã gửi lệnh tới Core Operations
              {recommendation.core_command_id && (
                <span className="ml-1.5 font-mono">(#{recommendation.core_command_id})</span>
              )}
            </div>
          ) : (
            <Button
              type="button"
              variant="primary"
              disabled={!canClickSend || isSending}
              onClick={() => onSendToCore(recommendation.id)}
              title={!canSendToCore ? "Chỉ Admin hoặc Manager mới có quyền gửi lệnh tới Core Operations" : undefined}
            >
              <Send size={15} aria-hidden="true" />
              <span>{isSending ? "Đang gửi lệnh..." : "Gửi lệnh tới Core Operations"}</span>
            </Button>
          )}
          {!canSendToCore && !recommendation.sent_to_core && (
            <p className="text-[11px] text-status-warning-text">
              Thiếu quyền Admin/Manager: chỉ có thể xem khuyến nghị, không thể gửi lệnh điều khiển bơm.
            </p>
          )}
        </div>
      </div>

      {recommendation.blocked_reason && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-xl border border-status-critical-border bg-status-critical-bg p-3.5 text-sm text-status-critical-text"
        >
          <Lock size={18} className="mt-0.5 shrink-0" aria-hidden="true" />
          <div>
            <p className="font-bold">Bơm bị khóa an toàn — Không thể tạo lệnh tưới</p>
            <p className="mt-0.5 text-xs">{getBlockedReasonText(recommendation.blocked_reason)}</p>
          </div>
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <StatCard
          label="Quyết định"
          value={recommendation.blocked_reason ? "Bị khóa" : recommendation.should_irrigate ? "Nên tưới" : "Chưa cần tưới"}
          toneClass={
            recommendation.blocked_reason
              ? "text-status-critical-text text-lg"
              : recommendation.should_irrigate
                ? "text-brand-700 text-lg"
                : "text-ink text-lg"
          }
        />
        <StatCard
          label="Thời lượng gợi ý"
          value={fmtNum(recommendation.duration_minutes, "phút", 0)}
        />
        <StatCard
          label="Giờ tưới tối ưu"
          value={recommendation.irrigation_time || "—"}
        />
        <StatCard
          label="Độ tin cậy AI"
          value={fmtPercent(recommendation.confidence)}
        />
        <StatCard
          label="Độ ẩm đất"
          value={fmtNum(recommendation.soil_moisture, "%", 1)}
          icon={Droplet}
        />
        <StatCard
          label="Mực nước bồn (Cả nhà kính)"
          value={fmtNum(recommendation.water_level, "%", 0)}
          icon={Waves}
          toneClass={
            recommendation.water_level !== null && recommendation.water_level < 15
              ? "text-status-critical-text"
              : "text-ink"
          }
        />
      </div>

      {recommendation.reason && (
        <div className="rounded-lg border border-border bg-surface-subtle p-3 text-sm text-ink">
          <span className="font-semibold">Phân tích tổng hợp: </span>
          <span>{recommendation.reason}</span>
        </div>
      )}

      {savings && (
        <div className="grid grid-cols-2 gap-3 rounded-lg border border-status-ok-border bg-status-ok-bg p-3 text-xs text-status-ok-text sm:grid-cols-4">
          <div>
            <p className="opacity-80">Tiết kiệm dự kiến</p>
            <p className="mt-0.5 text-sm font-bold tabular-nums">
              {fmtNum(savings.saved_water_liters, "L", 1)} ({fmtPercent(savings.saved_percentage)})
            </p>
          </div>
          <div>
            <p className="opacity-80">Lượng nước tối ưu</p>
            <p className="mt-0.5 text-sm font-bold tabular-nums">{fmtNum(savings.optimized_water_usage, "L", 1)}</p>
          </div>
          <div>
            <p className="opacity-80">Mức dùng thông thường</p>
            <p className="mt-0.5 text-sm font-bold tabular-nums">{fmtNum(savings.current_water_usage, "L", 1)}</p>
          </div>
          <div>
            <p className="opacity-80">Trạng thái gửi lệnh</p>
            <p className="mt-0.5 text-sm font-bold">
              {recommendation.sent_to_core ? (recommendation.status || "Đã gửi") : "Chờ xác nhận"}
            </p>
          </div>
        </div>
      )}

      <AdvisoryList advisories={recommendation.advisories} sensorMap={sensorMap} />

      {recommendation.zones?.length > 0 && (
        <div className="space-y-2">
          <p className="text-xs font-semibold text-ink">Chi tiết từng zone:</p>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {recommendation.zones.map((z, idx) => (
              <div
                key={`${z.greenhouse_id || "gh"}_${z.zone_id || idx}`}
                className="rounded-lg border border-border bg-surface-subtle p-3 text-xs space-y-1.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-bold text-ink">
                    {(z.greenhouse_id || recommendation.greenhouse_id || "").toUpperCase()} / {(z.zone_id || "").toUpperCase()}
                  </span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                      z.should_irrigate
                        ? "bg-brand-50 text-brand-700"
                        : "bg-surface-muted text-ink-muted"
                    }`}
                  >
                    {z.should_irrigate ? "Cần tưới" : "Ổn định"}
                  </span>
                </div>
                <p className="text-ink-muted">
                  Độ ẩm đất: <strong className="text-ink tabular-nums">{fmtNum(z.soil_moisture, "%", 1)}</strong>
                </p>
                <p className="text-ink-muted">
                  Thời lượng: <strong className="text-ink tabular-nums">{fmtNum(z.duration_minutes, "phút", 0)}</strong>
                  {" · "}
                  <strong className="text-ink tabular-nums">{fmtNum(z.recommended_water_liters, "L", 1)}</strong>
                </p>
                {z.irrigation_time && (
                  <p className="text-ink-muted">Giờ tưới: <strong className="text-ink">{z.irrigation_time}</strong></p>
                )}
                {(z.reason || z.status_summary) && (
                  <p className="pt-1 text-ink-subtle leading-relaxed">{z.reason || z.status_summary}</p>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </Card>
  );
};

const RecommendationHistoryCard = ({
  item,
  sensorMap,
  canSendToCore,
  sendingId,
  onSend,
}) => {
  const { recommendation, status, result, displayTimestamp, isActionable, sent_to_core, core_command_id, water_savings } = item;
  const blockedReason = recommendation?.blocked_reason;
  const badge = getStatusBadge(status, sent_to_core, blockedReason);
  const StatusIcon = badge.icon;
  const isSending = sendingId === item.id;

  return (
    <Card className="flex flex-col justify-between gap-3">
      <div className="space-y-3">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <span className="inline-flex items-center rounded-md border border-border bg-surface-muted px-2 py-0.5 text-xs font-bold text-ink">
              {(item.greenhouse_id || "—").toUpperCase()} / {item.zone_id === "all" ? "Tất cả zone" : (item.zone_id || "—").toUpperCase()}
            </span>
            <p className="mt-1 truncate text-xs text-ink-subtle font-mono">{item.id}</p>
          </div>
          <span className={`inline-flex shrink-0 items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-semibold ${badge.className}`}>
            <StatusIcon size={13} aria-hidden="true" />
            <span>{badge.label}</span>
          </span>
        </div>

        <p className="text-xs text-ink-muted">
          Thời gian: <span className="font-medium text-ink">{displayTimestamp}</span>
        </p>

        {blockedReason && (
          <div className="rounded-lg border border-status-critical-border bg-status-critical-bg px-2.5 py-2 text-xs text-status-critical-text">
            {getBlockedReasonText(blockedReason)}
          </div>
        )}

        <div className="rounded-lg border border-border bg-surface-subtle p-3 text-xs space-y-1.5">
          <p className="font-semibold text-ink">
            {recommendation?.should_irrigate ? "Đề xuất tưới" : "Không đề xuất tưới"}
            {recommendation?.duration_minutes !== null && recommendation?.duration_minutes !== undefined && (
              <span className="ml-1.5 font-normal text-ink-muted">
                ({fmtNum(recommendation.duration_minutes, "phút", 0)})
              </span>
            )}
          </p>
          <p className="text-ink-muted leading-relaxed">{recommendation?.reason || "Không có diễn giải chi tiết."}</p>
          {recommendation?.zones?.length > 0 && (
            <div className="mt-1.5 space-y-1 border-t border-border pt-1.5">
              {recommendation.zones.map((z, idx) => (
                <div key={`${z.zone_id || idx}`} className="flex items-center justify-between gap-2 text-[11px]">
                  <span className="font-semibold text-ink">{(z.zone_id || "").toUpperCase()}</span>
                  <span className="text-ink-muted">
                    {z.should_irrigate
                      ? `${fmtNum(z.duration_minutes, "phút", 0)} · ${fmtNum(z.recommended_water_liters, "L", 1)}`
                      : "Không tưới"}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>

        {water_savings && (
          <p className="text-xs text-status-ok-text">
            Tiết kiệm ước tính: <strong className="tabular-nums">{fmtNum(water_savings.saved_water_liters, "L", 1)}</strong>
          </p>
        )}

        <AdvisoryList advisories={recommendation?.advisories} sensorMap={sensorMap} />

        {core_command_id && (
          <p className="text-xs text-ink-muted">
            Mã lệnh Core: <span className="font-mono font-semibold text-ink">{core_command_id}</span>
          </p>
        )}

        {result && (
          <div className="rounded-lg border border-status-ok-border bg-status-ok-bg p-2.5 text-xs text-status-ok-text space-y-0.5">
            <p className="font-semibold">Kết quả thực thi:</p>
            <p>
              Hoàn thành: {result.irrigation_completed ? "Có" : "Không"} · Thời lượng: {fmtNum(result.actual_duration, "phút", 1)}
            </p>
            {result.soil_moisture_before !== null && result.soil_moisture_before !== undefined && (
              <p>
                Độ ẩm đất: {fmtNum(result.soil_moisture_before, "%", 1)} → {fmtNum(result.soil_moisture_after, "%", 1)}
              </p>
            )}
          </div>
        )}
      </div>

      {isActionable && (
        <div className="pt-1">
          <Button
            type="button"
            variant="primary"
            size="sm"
            className="w-full"
            disabled={!canSendToCore || isSending}
            onClick={() => onSend(item.id)}
            title={!canSendToCore ? "Chỉ Admin hoặc Manager mới có quyền gửi lệnh" : undefined}
          >
            <Send size={14} aria-hidden="true" />
            <span>
              {!canSendToCore
                ? "Cần quyền Admin/Manager"
                : isSending
                  ? "Đang gửi lệnh..."
                  : "Gửi lệnh tới Core Operations"}
            </span>
          </Button>
        </div>
      )}
    </Card>
  );
};

const OptimizedScheduleDisplay = ({ scheduleData, plantLabelMap }) => {
  if (!scheduleData || !Array.isArray(scheduleData.schedule) || scheduleData.schedule.length === 0) {
    return (
      <EmptyState
        icon={CalendarCheck}
        title="Chưa đủ dữ liệu để tạo lịch tưới tối ưu"
        description="Hệ thống cần thêm lịch sử cảm biến và sự kiện tưới trong khoảng thời gian đã chọn."
      />
    );
  }

  const dayOrder = DAYS_OF_WEEK.map((d) => d.value);
  const sortedDays = [...scheduleData.schedule].sort(
    (a, b) => dayOrder.indexOf(a.day) - dayOrder.indexOf(b.day)
  );

  return (
    <Card className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-base font-bold text-ink sm:text-lg">
            Lịch tưới tối ưu tuần — {(scheduleData.greenhouse_id || "—").toUpperCase()} / {(scheduleData.zone_id || "—").toUpperCase()}
          </h3>
          <p className="mt-1 text-xs text-ink-muted">
            Cây trồng: <strong className="text-ink">{plantLabelMap[scheduleData.plant_type] || scheduleData.plant_type}</strong>
            {" · "}
            Chu kỳ phân tích: <strong className="text-ink">{fmtNum(scheduleData.analysis_period_days, "ngày", 0)}</strong>
            {" · "}
            Số điểm dữ liệu: <strong className="text-ink tabular-nums">{fmtNum(scheduleData.data_points_analyzed, "", 0)}</strong>
          </p>
        </div>
      </div>

      {scheduleData.recommendation && (
        <div className="rounded-lg border border-border bg-surface-subtle p-3 text-sm text-ink">
          {scheduleData.recommendation}
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
        {sortedDays.map((dayEntry) => (
          <div key={dayEntry.day} className="rounded-lg border border-border bg-surface-subtle p-3.5">
            <h4 className="mb-2 border-b border-border pb-1.5 text-sm font-bold text-ink">
              {DAYS_OF_WEEK.find((d) => d.value === dayEntry.day)?.label || dayEntry.day}
            </h4>
            {Array.isArray(dayEntry.schedule) && dayEntry.schedule.length > 0 ? (
              <ul className="space-y-2 text-xs">
                {dayEntry.schedule.map((slot, idx) => (
                  <li key={idx} className="rounded-md border border-border bg-surface p-2 space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1 font-semibold text-ink tabular-nums">
                        <Clock4 size={13} className="text-brand-700" aria-hidden="true" />
                        {slot.time} · {fmtNum(slot.duration_minutes, "phút", 0)}
                      </span>
                      <span className="rounded-full bg-status-ok-bg px-2 py-0.5 text-[11px] font-semibold text-status-ok-text tabular-nums">
                        Hiệu quả {fmtPercent(slot.effectiveness)}
                      </span>
                    </div>
                    {slot.reason && <p className="text-ink-subtle leading-relaxed">{slot.reason}</p>}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-xs italic text-ink-subtle">Không có khung giờ tưới.</p>
            )}
          </div>
        ))}
      </div>
    </Card>
  );
};

const AIRecommendationsPage = () => {
  const { hasRole } = useAuth();
  const canSendToCore = hasRole("admin") || hasRole("manager");

  const [catalog, setCatalog] = useState(null);
  const [zonesData, setZonesData] = useState({ greenhouses: DEFAULT_GREENHOUSES });

  // Form tạo khuyến nghị mới
  const [createGh, setCreateGh] = useState(DEFAULT_GREENHOUSE_ID);
  const [createZone, setCreateZone] = useState("all");
  const [createPlant, setCreatePlant] = useState("tomato");
  const [createPriority, setCreatePriority] = useState("normal");
  const [isCreating, setIsCreating] = useState(false);
  const [createError, setCreateError] = useState("");
  const [latestCreated, setLatestCreated] = useState(null);
  const [sendingId, setSendingId] = useState(null);

  // Tabs & bộ lọc
  const [activeTab, setActiveTab] = useState("history");
  const [histGh, setHistGh] = useState("all");
  const [histZone, setHistZone] = useState("all");
  const [histDays, setHistDays] = useState(14);
  const [history, setHistory] = useState([]);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [historyError, setHistoryError] = useState("");

  const [optGh, setOptGh] = useState(DEFAULT_GREENHOUSE_ID);
  const [optZone, setOptZone] = useState(DEFAULT_ZONE_ID);
  const [optPlant, setOptPlant] = useState("tomato");
  const [optDays, setOptDays] = useState(14);
  const [optimizedSchedule, setOptimizedSchedule] = useState(null);
  const [optLoading, setOptLoading] = useState(false);
  const [optError, setOptError] = useState("");

  const [notification, setNotification] = useState({ show: false, message: "", type: "success" });

  const historyAbortRef = useRef(null);
  const optAbortRef = useRef(null);

  const showToast = useCallback((message, type = "success") => {
    setNotification({
      show: true,
      message,
      type,
      onClose: () => setNotification((p) => ({ ...p, show: false })),
    });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      aiRecommendationsService.getCatalog({ signal: controller.signal }),
      aiRecommendationsService.getZones({ signal: controller.signal }),
    ]).then(([catRes, zonesRes]) => {
      if (catRes?.data) setCatalog(catRes.data);
      if (zonesRes?.data?.greenhouses?.length) {
        setZonesData(zonesRes.data);
      }
    });
    return () => controller.abort();
  }, []);

  const greenhouses = useMemo(
    () => (zonesData?.greenhouses?.length ? zonesData.greenhouses : DEFAULT_GREENHOUSES),
    [zonesData]
  );

  const createZoneOptions = useMemo(() => {
    const found = greenhouses.find((g) => g.greenhouse_id === createGh) || greenhouses[0];
    return found?.zones || [];
  }, [greenhouses, createGh]);

  const histZoneOptions = useMemo(() => {
    if (histGh === "all") {
      return ["z1", "z2", "z3", "z4"].map((zone_id) => ({ zone_id }));
    }
    const found = greenhouses.find((g) => g.greenhouse_id === histGh);
    return found?.zones || [];
  }, [greenhouses, histGh]);

  const optZoneOptions = useMemo(() => {
    const found = greenhouses.find((g) => g.greenhouse_id === optGh) || greenhouses[0];
    return found?.zones || [];
  }, [greenhouses, optGh]);

  const plantOptions = useMemo(() => buildPlantProfileOptions(catalog), [catalog]);
  const plantLabelMap = useMemo(
    () => Object.fromEntries(plantOptions.map((o) => [o.value, o.label])),
    [plantOptions]
  );
  const sensorMap = useMemo(() => {
    const list = catalog?.sensors?.length ? catalog.sensors : FALLBACK_SENSORS;
    return Object.fromEntries(list.map((s) => [s.sensor_type, s]));
  }, [catalog]);

  const fetchHistory = useCallback(async ({ forceRefresh = false } = {}) => {
    historyAbortRef.current?.abort();
    const controller = new AbortController();
    historyAbortRef.current = controller;

    setHistoryLoading(true);
    setHistoryError("");
    const result = await aiRecommendationsService.getRecommendationHistory({
      gh: histGh,
      zone: histZone,
      days: histDays,
      limit: 20,
      forceRefresh,
      signal: controller.signal,
    });
    if (result.canceled || controller.signal.aborted) return;

    if (result.success) {
      setHistory(result.data);
      setHistoryError("");
    } else {
      setHistoryError(result.error || "Lỗi tải lịch sử khuyến nghị.");
      setHistory(result.data || []);
    }
    setHistoryLoading(false);
  }, [histGh, histZone, histDays]);

  const fetchOptimizedSchedule = useCallback(async ({ forceRefresh = false } = {}) => {
    optAbortRef.current?.abort();
    const controller = new AbortController();
    optAbortRef.current = controller;

    setOptLoading(true);
    setOptError("");
    const result = await aiRecommendationsService.getOptimizedSchedule({
      gh: optGh,
      zone: optZone,
      plant_type: optPlant,
      days: optDays,
      forceRefresh,
      signal: controller.signal,
    });
    if (result.canceled || controller.signal.aborted) return;

    if (result.success) {
      setOptimizedSchedule(result.data);
      setOptError("");
    } else {
      setOptError(result.error || "Lỗi tải lịch tưới tối ưu.");
      setOptimizedSchedule(result.data || null);
    }
    setOptLoading(false);
  }, [optGh, optZone, optPlant, optDays]);

  useEffect(() => {
    if (activeTab === "history") {
      fetchHistory();
    }
    return () => historyAbortRef.current?.abort();
  }, [activeTab, fetchHistory]);

  useEffect(() => {
    if (activeTab === "optimizedSchedule") {
      fetchOptimizedSchedule();
    }
    return () => optAbortRef.current?.abort();
  }, [activeTab, fetchOptimizedSchedule]);

  const handleCreateRecommendation = async (e) => {
    e.preventDefault();
    setIsCreating(true);
    setCreateError("");
    const result = await aiRecommendationsService.createRecommendation({
      greenhouse_id: createGh,
      zone_id: createZone,
      plant_types: [createPlant],
      priority: createPriority,
      auto_send: false,
    });
    setIsCreating(false);

    if (result.success && result.data) {
      setLatestCreated(result.data);
      showToast("Đã phân tích và tạo khuyến nghị mới.", "success");
      if (activeTab === "history") {
        fetchHistory({ forceRefresh: true });
      }
    } else {
      const errMsg = result.error || "Không thể tạo khuyến nghị tưới.";
      setCreateError(errMsg);
      showToast(errMsg, "error");
    }
  };

  const handleSendToCore = async (recId) => {
    if (!recId || sendingId) return;
    setSendingId(recId);
    const result = await aiRecommendationsService.sendRecommendationToCore(recId, {
      priority: createPriority === "high" ? "high" : "high",
    });
    setSendingId(null);

    if (result.success) {
      const cmdId = result.data?.core_command_id || result.data?.command_id || null;
      const newStatus = result.data?.status || "sent_to_core";
      showToast(result.data?.message || "Đã gửi lệnh tới Core Operations!", "success");
      setLatestCreated((prev) =>
        prev && prev.id === recId
          ? { ...prev, sent_to_core: true, status: newStatus, core_command_id: cmdId || prev.core_command_id }
          : prev
      );
      fetchHistory({ forceRefresh: true });
    } else {
      showToast(result.error || "Gửi lệnh tới Core Operations thất bại.", "error");
    }
  };

  return (
    <div className="space-y-6">
      {notification.show && notification.onClose && (
        <NotificationToast
          message={notification.message}
          type={notification.type}
          onClose={notification.onClose}
        />
      )}

      <PageHeader
        title="Khuyến nghị tưới thông minh AI"
        icon={Lightbulb}
        description="Phân tích dữ liệu 10 cảm biến theo loại cây trồng, kiểm tra khóa an toàn bồn nước và tối ưu lịch tưới."
      />

      {/* Khối tạo khuyến nghị mới */}
      <Card>
        <form onSubmit={handleCreateRecommendation} className="space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="flex items-center gap-2 text-base font-bold text-ink">
              <Sparkles size={18} className="text-brand-700" aria-hidden="true" />
              <span>Tạo khuyến nghị tưới mới</span>
            </h2>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5 lg:items-end">
            <Field id="rec-create-gh" label="Nhà kính">
              <Select
                id="rec-create-gh"
                value={createGh}
                onChange={(e) => setCreateGh(e.target.value)}
              >
                {greenhouses.map((g) => (
                  <option key={g.greenhouse_id} value={g.greenhouse_id}>
                    {g.greenhouse_id.toUpperCase()}
                  </option>
                ))}
              </Select>
            </Field>

            <Field id="rec-create-zone" label="Phạm vi Zone">
              <Select
                id="rec-create-zone"
                value={createZone}
                onChange={(e) => setCreateZone(e.target.value)}
              >
                <option value="all">Tất cả 4 zone</option>
                {createZoneOptions.map((z) => (
                  <option key={z.zone_id} value={z.zone_id}>
                    {z.zone_id.toUpperCase()}
                  </option>
                ))}
              </Select>
            </Field>

            <Field id="rec-create-plant" label="Loại cây trồng">
              <Select
                id="rec-create-plant"
                value={createPlant}
                onChange={(e) => setCreatePlant(e.target.value)}
              >
                {plantOptions.map((p) => (
                  <option key={p.value} value={p.value}>
                    {DEFAULT_PLANT_PROFILES[p.value]?.label || p.label}
                  </option>
                ))}
              </Select>
            </Field>

            <Field id="rec-create-priority" label="Mức ưu tiên">
              <Select
                id="rec-create-priority"
                value={createPriority}
                onChange={(e) => setCreatePriority(e.target.value)}
              >
                <option value="normal">Bình thường</option>
                <option value="high">Cao</option>
              </Select>
            </Field>

            <Button type="submit" variant="primary" disabled={isCreating} className="w-full">
              <Sparkles size={16} aria-hidden="true" />
              <span>{isCreating ? "Đang phân tích..." : "Phân tích & Tạo khuyến nghị"}</span>
            </Button>
          </div>

          {createError && <ErrorState message={createError} />}
        </form>
      </Card>

      <RecommendationResultPanel
        recommendation={latestCreated}
        sensorMap={sensorMap}
        plantLabelMap={plantLabelMap}
        canSendToCore={canSendToCore}
        sendingId={sendingId}
        onSendToCore={handleSendToCore}
      />

      {/* Tabs lịch sử & lịch tối ưu tuần */}
      <div className="space-y-4">
        <Tabs
          ariaLabel="Nhóm khuyến nghị AI"
          value={activeTab}
          onChange={setActiveTab}
          tabs={[
            { value: "history", label: "Lịch sử khuyến nghị" },
            { value: "optimizedSchedule", label: "Lịch tưới tối ưu tuần" },
          ]}
        />

        {activeTab === "history" && (
          <div className="space-y-4">
            <Card className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 sm:flex-1 sm:max-w-xl">
                <Field id="hist-gh-filter" label="Lọc Nhà kính">
                  <Select
                    id="hist-gh-filter"
                    value={histGh}
                    onChange={(e) => {
                      setHistGh(e.target.value);
                      setHistZone("all");
                    }}
                  >
                    <option value="all">Tất cả nhà kính</option>
                    {greenhouses.map((g) => (
                      <option key={g.greenhouse_id} value={g.greenhouse_id}>
                        {g.greenhouse_id.toUpperCase()}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field id="hist-zone-filter" label="Lọc Zone">
                  <Select
                    id="hist-zone-filter"
                    value={histZone}
                    onChange={(e) => setHistZone(e.target.value)}
                  >
                    <option value="all">Tất cả zone</option>
                    {histZoneOptions.map((z) => (
                      <option key={z.zone_id} value={z.zone_id}>
                        {z.zone_id.toUpperCase()}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field id="hist-days-filter" label="Khoảng thời gian">
                  <Select
                    id="hist-days-filter"
                    value={histDays}
                    onChange={(e) => setHistDays(Number(e.target.value))}
                  >
                    <option value={7}>7 ngày gần đây</option>
                    <option value={14}>14 ngày gần đây</option>
                    <option value={30}>30 ngày gần đây</option>
                  </Select>
                </Field>
              </div>
              <Button
                type="button"
                variant="secondary"
                onClick={() => fetchHistory({ forceRefresh: true })}
                disabled={historyLoading}
              >
                <RefreshCw size={15} className={historyLoading ? "animate-spin" : ""} aria-hidden="true" />
                <span>Làm mới</span>
              </Button>
            </Card>

            {historyError && (
              <ErrorState
                message={historyError}
                onRetry={() => fetchHistory({ forceRefresh: true })}
              />
            )}

            {historyLoading ? (
              <Card className="py-10 text-center text-sm text-ink-muted">
                Đang tải lịch sử khuyến nghị...
              </Card>
            ) : history.length === 0 ? (
              <EmptyState
                icon={History}
                title="Chưa có lịch sử khuyến nghị"
                description="Hãy tạo một khuyến nghị tưới mới ở phía trên hoặc mở rộng bộ lọc ngày."
              />
            ) : (
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
                {history.map((item) => (
                  <RecommendationHistoryCard
                    key={item.id}
                    item={item}
                    sensorMap={sensorMap}
                    canSendToCore={canSendToCore}
                    sendingId={sendingId}
                    onSend={handleSendToCore}
                  />
                ))}
              </div>
            )}
          </div>
        )}

        {activeTab === "optimizedSchedule" && (
          <div className="space-y-4">
            <Card className="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:flex-1">
                <Field id="opt-gh" label="Nhà kính">
                  <Select
                    id="opt-gh"
                    value={optGh}
                    onChange={(e) => setOptGh(e.target.value)}
                  >
                    {greenhouses.map((g) => (
                      <option key={g.greenhouse_id} value={g.greenhouse_id}>
                        {g.greenhouse_id.toUpperCase()}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field id="opt-zone" label="Zone">
                  <Select
                    id="opt-zone"
                    value={optZone}
                    onChange={(e) => setOptZone(e.target.value)}
                  >
                    {optZoneOptions.map((z) => (
                      <option key={z.zone_id} value={z.zone_id}>
                        {z.zone_id.toUpperCase()}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field id="opt-plant" label="Cây trồng">
                  <Select
                    id="opt-plant"
                    value={optPlant}
                    onChange={(e) => setOptPlant(e.target.value)}
                  >
                    {plantOptions.map((p) => (
                      <option key={p.value} value={p.value}>
                        {DEFAULT_PLANT_PROFILES[p.value]?.label || p.label}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field id="opt-days" label="Số ngày phân tích">
                  <Select
                    id="opt-days"
                    value={optDays}
                    onChange={(e) => setOptDays(Number(e.target.value))}
                  >
                    <option value={7}>7 ngày</option>
                    <option value={14}>14 ngày</option>
                    <option value={30}>30 ngày</option>
                  </Select>
                </Field>
              </div>
              <Button
                type="button"
                variant="secondary"
                onClick={() => fetchOptimizedSchedule({ forceRefresh: true })}
                disabled={optLoading}
              >
                <RefreshCw size={15} className={optLoading ? "animate-spin" : ""} aria-hidden="true" />
                <span>Tính lại lịch</span>
              </Button>
            </Card>

            {optError && (
              <ErrorState
                message={optError}
                onRetry={() => fetchOptimizedSchedule({ forceRefresh: true })}
              />
            )}

            {optLoading ? (
              <Card className="py-10 text-center text-sm text-ink-muted">
                Đang tính toán lịch tưới tối ưu...
              </Card>
            ) : (
              <OptimizedScheduleDisplay scheduleData={optimizedSchedule} plantLabelMap={plantLabelMap} />
            )}
          </div>
        )}
      </div>
    </div>
  );
};

export default AIRecommendationsPage;
