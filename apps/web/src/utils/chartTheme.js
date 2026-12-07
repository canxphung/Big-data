// src/utils/chartTheme.js
// Bảng màu dùng chung cho biểu đồ Recharts (không dùng màu trạng thái làm màu series).

export const CHART_UI = {
  grid: "#e2e8f0",
  axisText: "#64748b",
  titleText: "#0f172a",
  cursor: "#64748b",
};

export const CHART_SERIES = {
  primary: "#3730a3",
  primaryBand: "#818cf8",
  normalBand: "#f0fdf4",
  soil: "#0891b2",
  temperature: "#9d174d",
  humidity: "#3730a3",
  light: "#7c3aed",
  prediction: "#7c3aed",
  correlation: "#0369a1",
};

// Thứ tự cố định theo zone (ΔE >= 14); từ zone thứ 5 trở đi dùng xám mảnh #94a3b8.
export const ZONE_SERIES_COLORS = ["#3730a3", "#7c3aed", "#9d174d", "#0891b2"];
export const ZONE_OVERFLOW_COLOR = "#94a3b8";

export function zoneSeriesStroke(index) {
  if (index >= ZONE_SERIES_COLORS.length) {
    return { color: ZONE_OVERFLOW_COLOR, width: 1.5 };
  }
  return { color: ZONE_SERIES_COLORS[index], width: 2 };
}
