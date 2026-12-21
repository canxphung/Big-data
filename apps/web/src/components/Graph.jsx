// src/components/Graph.jsx
// Biểu đồ chuỗi thời gian Recharts: mặc định 3 biểu đồ nhỏ xếp chồng; hỗ trợ truyền `panels` tùy biến
// (một cảm biến chính hoặc nhiều cảm biến từ catalog), luôn ngắt đường tại giá trị null (mất tín hiệu).
import React from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { EmptyState } from "./ui/StateBlocks";
import { CHART_SERIES, CHART_UI } from "../utils/chartTheme";

const DEFAULT_PANELS = [
  {
    key: "soil",
    label: "Độ ẩm đất (%)",
    unit: "%",
    color: CHART_SERIES.soil,
    domain: [0, 100],
  },
  {
    key: "temp",
    label: "Nhiệt độ không khí (°C)",
    unit: "°C",
    color: CHART_SERIES.temperature,
    domain: ["dataMin - 2", "dataMax + 2"],
  },
  {
    key: "humidity",
    label: "Độ ẩm không khí (%)",
    unit: "%",
    color: CHART_SERIES.humidity,
    domain: [0, 100],
  },
];

const formatTick = (v) =>
  Number.isFinite(v) ? Number(v).toLocaleString("vi-VN", { maximumFractionDigits: 1 }) : "";

const Graph = ({ data, title = "", panels = DEFAULT_PANELS, heightClass = "h-44" }) => {
  if (!data || data.length === 0) {
    return (
      <EmptyState
        title="Không có dữ liệu biểu đồ"
        description="Không có bản đo hợp lệ trong 24 giờ qua."
      />
    );
  }

  return (
    <div className="space-y-4">
      {title && <h3 className="text-base font-semibold text-ink">{title}</h3>}
      {panels.map((panel, index) => (
        <div key={panel.key} className={index > 0 ? "border-t border-border pt-4" : ""}>
          <div className="mb-1.5 flex items-center justify-between">
            <span className="inline-flex items-center gap-2 text-xs font-semibold text-ink-muted">
              <span
                className="inline-block h-2.5 w-2.5 rounded-full"
                style={{ backgroundColor: panel.color }}
                aria-hidden="true"
              />
              <span>{panel.label}</span>
            </span>
          </div>
          <div className={`${heightClass} w-full`}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={data} margin={{ top: 8, right: 12, bottom: 0, left: -4 }}>
                <CartesianGrid strokeDasharray="3 3" stroke={CHART_UI.grid} />
                <XAxis
                  dataKey="time"
                  tick={{ fontSize: 11, fill: CHART_UI.axisText }}
                  minTickGap={42}
                />
                <YAxis
                  width={48}
                  domain={panel.domain || ["auto", "auto"]}
                  tick={{ fontSize: 11, fill: CHART_UI.axisText }}
                  tickFormatter={formatTick}
                />
                <Tooltip
                  cursor={{ stroke: CHART_UI.cursor, strokeDasharray: "3 3" }}
                  labelFormatter={(_, payload) => payload?.[0]?.payload?.label || payload?.[0]?.payload?.time || ""}
                  formatter={(value) => [
                    value === null || value === undefined || !Number.isFinite(Number(value))
                      ? "Thiếu dữ liệu"
                      : `${Number(value).toLocaleString("vi-VN", { maximumFractionDigits: 2 })}${panel.unit ? ` ${panel.unit}` : ""}`,
                    panel.label,
                  ]}
                />
                <Line
                  type="monotone"
                  dataKey={panel.key}
                  name={panel.label}
                  stroke={panel.color}
                  strokeWidth={2}
                  dot={false}
                  connectNulls={false}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>
      ))}
    </div>
  );
};

export default Graph;