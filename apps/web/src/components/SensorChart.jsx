import React, { useMemo } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { CHART_UI, CHART_SERIES } from "../utils/chartTheme";

const SensorChart = ({
  title,
  chartData,
  yAxisLabel = "Value",
  lineColor = CHART_SERIES.primary,
}) => {
  const data = useMemo(() => {
    const labels = chartData?.labels || [];
    const values = chartData?.values || [];
    return labels.map((label, index) => ({
      label,
      value: values[index] ?? null,
    }));
  }, [chartData]);

  // yAxisLabel là tên đại lượng (vd. "Hệ số Tương quan"), không phải đơn vị: dùng làm tên series trong tooltip.
  const seriesName = yAxisLabel === "Value" ? title || "Giá trị" : yAxisLabel;

  return (
    <div className="flex h-72 flex-col rounded-xl border border-border bg-surface p-4 md:h-80">
      {title && (
        <h3 className="mb-3 text-center text-base font-semibold text-ink">
          {title}
        </h3>
      )}
      <div className="min-h-0 flex-1">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={data} margin={{ top: 8, right: 16, bottom: 20, left: 8 }}>
            <CartesianGrid strokeDasharray="3 3" stroke={CHART_UI.grid} vertical={false} />
            <XAxis
              dataKey="label"
              tick={{ fontSize: 12, fill: CHART_UI.axisText }}
              label={{
                value: "Thời gian (Giờ trong ngày)",
                position: "insideBottom",
                offset: -12,
                fontSize: 12,
                fill: CHART_UI.axisText,
              }}
            />
            <YAxis
              tick={{ fontSize: 12, fill: CHART_UI.axisText }}
              label={{
                value: yAxisLabel,
                angle: -90,
                position: "insideLeft",
                fontSize: 13,
                fill: CHART_UI.axisText,
              }}
            />
            <Tooltip
              cursor={{ stroke: CHART_UI.cursor, strokeDasharray: "3 3" }}
              formatter={(value) => [
                value === null || value === undefined ? "—" : Number(value).toLocaleString("vi-VN", { maximumFractionDigits: 3 }),
                seriesName,
              ]}
            />
            <Line
              type="monotone"
              dataKey="value"
              name={title}
              stroke={lineColor}
              strokeWidth={2}
              dot={{ r: 4, fill: lineColor }}
              activeDot={{ r: 6 }}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
};

export default SensorChart;
