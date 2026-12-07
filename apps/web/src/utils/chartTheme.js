// src/utils/chartTheme.js
// Bảng màu dùng chung cho các biểu đồ Recharts (Graph, HistoryChart, ZoneComparisonChart, SensorChart).

export const CHART_UI = {
  grid: "#e5e7eb",
  axisText: "#6b7280",
  titleText: "#1f2937",
};

export const CHART_SERIES = {
  primary: "#2563eb",
  primaryBand: "#3b82f6",
  normalBand: "#10b981",
  soil: "#0284c7",
  temperature: "#db2777",
  humidity: "#059669",
  light: "#d97706",
  prediction: "#7c3aed",
  correlation: "#2563eb",
};

// Màu phân biệt từng zone trên biểu đồ so sánh (đủ tương phản trên nền trắng).
export const ZONE_SERIES_COLORS = [
  "#2563eb",
  "#0891b2",
  "#d97706",
  "#db2777",
  "#16a34a",
  "#7c3aed",
  "#dc2626",
  "#475569",
];
