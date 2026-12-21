// src/utils/auditLogFormat.js
// Helper thuần cho Nhật ký điều khiển bơm (dùng chung cho auditLogService.js, AuditLog.jsx và node --test).
export const DEFAULT_TIMEZONE = "Asia/Ho_Chi_Minh";

export const SOURCE_OPTIONS = [
  { value: "", label: "Tất cả nguồn" },
  { value: "web", label: "Web" },
  { value: "telegram", label: "Telegram" },
  { value: "schedule", label: "Lịch tưới" },
  { value: "auto", label: "Tự động" },
  { value: "system", label: "Hệ thống" },
  { value: "local", label: "Tự tưới cục bộ" },
  { value: "unknown", label: "Không xác định" },
];

export const ACTION_OPTIONS = [
  { value: "", label: "Tất cả thao tác" },
  { value: "on", label: "Bật" },
  { value: "off", label: "Tắt" },
];

export const STATUS_OPTIONS = [
  { value: "", label: "Tất cả trạng thái" },
  { value: "pending", label: "Đang chờ" },
  { value: "applied", label: "Đã thực hiện" },
  { value: "rejected", label: "Bị từ chối" },
  { value: "expired", label: "Hết hạn" },
  { value: "failed", label: "Thất bại" },
];

const SOURCE_MAP = Object.fromEntries(SOURCE_OPTIONS.filter((o) => o.value).map((o) => [o.value, o.label]));
const ACTION_MAP = Object.fromEntries(ACTION_OPTIONS.filter((o) => o.value).map((o) => [o.value, o.label]));
const STATUS_MAP = Object.fromEntries(STATUS_OPTIONS.filter((o) => o.value).map((o) => [o.value, o.label]));

const RUN_STATUS_MAP = {
  running: "Đang chạy",
  running_uncertain: "Đang chạy (chưa rõ mốc bắt đầu)",
  completed: "Đã hoàn thành",
  unknown_duration: "Chưa xác định thời lượng",
};

const REASON_MAP = {
  control_held: "Bị từ chối do quyền điều khiển thủ công/ưu tiên cao hơn",
  idempotency_conflict: "Khóa chống trùng đã dùng cho lệnh khác",
  kafka_error: "Lỗi gửi lệnh vào Kafka",
  local_controller: "Thiết bị cục bộ từ chối lệnh",
  scope_mismatch: "Sai phạm vi nhà kính/zone",
  missing_field: "Thiếu trường dữ liệu lệnh",
  invalid_action: "Thao tác không hợp lệ",
  invalid_timestamp: "Mốc thời gian không hợp lệ",
  invalid_duration: "Thời lượng không hợp lệ",
  actuator_fault: "Lỗi thiết bị bơm",
  no_result: "Quá hạn không nhận được phản hồi thiết bị",
  early_stop: "Bị tắt sớm bởi lệnh khác",
  timeout: "Tự tắt khi hết thời lượng yêu cầu",
  local_auto_off: "Thiết bị tự tắt khi đủ ẩm",
  boot_changed: "Thiết bị khởi động lại (đổi boot_id)",
  missing_start: "Thiếu mốc bắt đầu xác thực (chỉ có trạng thái giữ lại)",
};

export const sourceLabel = (value) => SOURCE_MAP[value] || value || "Không xác định";
export const actionLabel = (value) => ACTION_MAP[value] || value || "—";
export const statusLabel = (value) => STATUS_MAP[value] || value || "—";
export const runStatusLabel = (value) => RUN_STATUS_MAP[value] || value || "—";
export const reasonLabel = (code, fallback = "") => REASON_MAP[code] || fallback || code || "";

export function formatDurationVi(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) {
    return "Chưa xác định";
  }
  const total = Math.max(0, Math.floor(Number(seconds)));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  const parts = [];
  if (hours > 0) parts.push(`${hours} giờ`);
  if (minutes > 0) parts.push(`${minutes} phút`);
  if (secs > 0 || parts.length === 0) parts.push(`${secs} giây`);
  return parts.join(" ");
}

export function formatActionWithDuration(action, durationS) {
  const base = actionLabel(action);
  if (action !== "on" || !durationS) return base;
  return `${base} ${formatDurationVi(durationS)}`;
}

export function formatInTimezone(isoString, timeZone = DEFAULT_TIMEZONE) {
  if (!isoString) return "—";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  return new Intl.DateTimeFormat("vi-VN", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

export function localDateTimeToUtcIso(value, offsetHours = 7) {
  if (!value || typeof value !== "string") return "";
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(value.trim());
  if (!match) return "";
  const [, y, m, d, hh, mm, ss = "00"] = match;
  const utcMs = Date.UTC(Number(y), Number(m) - 1, Number(d), Number(hh), Number(mm), Number(ss)) - offsetHours * 3600 * 1000;
  return new Date(utcMs).toISOString();
}

export function statusBadgeType(status) {
  if (status === "applied") return "normal";
  if (status === "pending") return "warning";
  if (status === "rejected" || status === "expired" || status === "failed") return "critical";
  return "unknown";
}

export function canViewAuditLog(hasRole) {
  if (typeof hasRole !== "function") return false;
  return Boolean(hasRole("admin") || hasRole("manager"));
}

export function buildAuditQueryParams(filters = {}, { limit = 50, cursor = null, includePaging = true } = {}) {
  const params = {};
  if (filters.gh) params.gh = filters.gh.trim();
  if (filters.zone) params.zone = filters.zone.trim();
  if (filters.user_id) params.user_id = filters.user_id.trim();
  if (filters.source) params.source = filters.source;
  if (filters.action) params.action = filters.action;
  if (filters.status) params.status = filters.status;
  if (filters.from) {
    const iso = filters.from.includes("Z") || /[+-]\d{2}:\d{2}$/.test(filters.from)
      ? filters.from
      : localDateTimeToUtcIso(filters.from);
    if (iso) params.from = iso;
  }
  if (filters.to) {
    const iso = filters.to.includes("Z") || /[+-]\d{2}:\d{2}$/.test(filters.to)
      ? filters.to
      : localDateTimeToUtcIso(filters.to);
    if (iso) params.to = iso;
  }
  if (includePaging) {
    params.limit = limit;
    if (cursor) params.cursor = cursor;
  }
  return params;
}
