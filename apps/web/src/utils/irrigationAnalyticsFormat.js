export const DEFAULT_TIMEZONE = "Asia/Ho_Chi_Minh";

export function number(value, digits = 2) {
  if (!Number.isFinite(value)) return "—";
  if (Math.abs(value) < 0.0000001) return "0";
  return value.toLocaleString("vi-VN", { maximumFractionDigits: digits });
}

export function litres(value) {
  return Number.isFinite(value) ? `${number(value)} L` : "—";
}

export function duration(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  const total = Math.max(0, Math.round(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  const parts = [];
  if (hours) parts.push(`${hours} giờ`);
  if (minutes) parts.push(`${minutes} phút`);
  if (secs || !parts.length) parts.push(`${secs} giây`);
  return parts.join(" ");
}

export function moisture(value) {
  return Number.isFinite(value) ? `${number(value)}%` : "—";
}

export function delta(value) {
  return Number.isFinite(value) ? `${value > 0 ? "+" : ""}${number(value)} điểm\u00A0%` : "—";
}

export function coverage(value) {
  return Number.isFinite(value) ? `${number(value * 100, 1)}%` : "—";
}

export function ratioPercent(part, total) {
  if (!Number.isFinite(part) || !Number.isFinite(total) || total <= 0) return "";
  return ` (${number((part / total) * 100, 0)}%)`;
}

export function efficiency(value, status = null) {
  if (status === "source_unavailable") return "Nguồn nhật ký lỗi";
  return Number.isFinite(value) ? `${number(value, 3)} điểm\u00A0%/L` : "Chưa đủ dữ liệu";
}

export function percentChange(value) {
  return Number.isFinite(value) ? `${value > 0 ? "+" : ""}${number(value, 1)}%` : "Không đủ đối chiếu";
}

export function formatDateTime(value, timeZone = DEFAULT_TIMEZONE) {
  if (!value || !Number.isFinite(Date.parse(value))) return "—";
  return new Intl.DateTimeFormat("vi-VN", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(new Date(value));
}

export function shortDay(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value || "")) return "—";
  const [, month, day] = value.split("-");
  return `${day}/${month}`;
}

export function weekRangeLabel(report) {
  if (!report?.week_start || !report?.week_end) return "—";
  const end = shiftDate(report.week_end, -1);
  const startYear = report.week_start.slice(0, 4);
  const endYear = end.slice(0, 4);
  if (startYear !== endYear) {
    return `${shortDay(report.week_start)}/${startYear}–${shortDay(end)}/${endYear}`;
  }
  return `${shortDay(report.week_start)}–${shortDay(end)}/${startYear}`;
}

export function shiftDate(value, days) {
  const [year, month, day] = value.split("-").map(Number);
  const date = new Date(Date.UTC(year, month - 1, day + days));
  return date.toISOString().slice(0, 10);
}

export function mondayOf(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value || "")) return "";
  const date = new Date(`${value}T00:00:00Z`);
  if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== value) return "";
  const weekday = date.getUTCDay();
  return shiftDate(value, weekday === 0 ? -6 : 1 - weekday);
}

function todayInTimezone(timeZone) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return `${values.year}-${values.month}-${values.day}`;
}

export function currentMonday(timeZone = DEFAULT_TIMEZONE) {
  const today = todayInTimezone(timeZone);
  const weekday = new Date(`${today}T00:00:00Z`).getUTCDay();
  return shiftDate(today, weekday === 0 ? -6 : 1 - weekday);
}

export const EXCLUSION_LABELS = {
  run_not_completed: "Lần bơm chưa hoàn thành",
  uncertain_start: "Mốc bắt đầu chưa chắc chắn",
  missing_stop: "Thiếu mốc tắt bơm",
  invalid_run_bounds: "Mốc bật/tắt không hợp lệ",
  invalid_actual_duration: "Thời lượng thực chưa được xác nhận",
  pending_post_moisture: "Chờ số đo sau tưới",
  raw_history_expired: "Số đo chi tiết đã quá thời gian lưu 30 ngày",
  readings_unavailable: "Không đọc được số đo chi tiết từ Cassandra",
  overlapping_irrigation: "Có lần tưới khác ảnh hưởng cửa sổ đo",
  flow_coverage: "Độ phủ lưu lượng dưới 80%",
  before_moisture_coverage: "Độ phủ độ ẩm trước tưới dưới 80%",
  after_moisture_coverage: "Độ phủ độ ẩm sau tưới dưới 80%",
};

export function exclusionLabel(reason) {
  return EXCLUSION_LABELS[reason] || reason;
}

export function inspectionLabel(value) {
  if (value === "ineffective_watering") return "Tưới nhiều nhưng độ ẩm không tăng";
  if (value === "pump_no_recorded_water") return "Bơm chạy nhưng chưa ghi nhận nước";
  return null;
}

export function runStateLabel(run) {
  if (run.waiting_post_moisture) return "Chờ số đo sau tưới";
  if (run.inspection) return inspectionLabel(run.inspection);
  if (run.status === "running") return "Đang chạy";
  if (run.status === "running_uncertain") return "Đang chạy (chưa rõ mốc bật)";
  if (run.status === "unknown_duration") return "Chưa xác định thời lượng";
  if (!run.confirmed) return "Chưa xác nhận thời gian chạy";
  if (!run.sufficient_data) return "Chưa đủ cơ sở";
  return "Đủ dữ liệu";
}

export function buildPrintModel(report) {
  if (!report) return null;
  return {
    title: "SmartWater · Báo cáo hiệu quả tưới",
    week_start: report.week_start,
    week_end: report.week_end,
    timezone: report.timezone,
    generated_at: report.generated_at || null,
    filters: { gh: report.filters?.gh || "", zone: report.filters?.zone || "" },
    provisional: Boolean(report.provisional),
    summary: { ...report.summary },
    comparison: report.comparison ? { ...report.comparison } : null,
    days: [...(report.days || [])],
    zones: [...(report.zones || [])],
    ranking: [...(report.ranking || [])],
    runs: [...(report.runs || [])],
    criteria: { ...report.criteria },
    data_quality: { ...report.data_quality },
  };
}

export function canViewIrrigationAnalytics(hasRole) {
  return typeof hasRole === "function" && (hasRole("admin") || hasRole("manager"));
}

export function analyticsParams(filters, { limit, cursor } = {}) {
  const params = { week_start: filters.week_start };
  if (filters.gh) params.gh = filters.gh;
  if (filters.zone) params.zone = filters.zone;
  if (limit !== undefined) params.limit = limit;
  if (cursor) params.cursor = cursor;
  return params;
}
