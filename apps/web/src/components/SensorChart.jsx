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

const SensorChart = ({
  title,
  chartData,
  yAxisLabel = "Value",
  lineColor = "rgb(75, 192, 192)",
}) => {
  const data = useMemo(() => {
    const labels = chartData?.labels || [];
    const values = chartData?.values || [];
    return labels.map((label, index) => ({
      label,
      value: values[index] ?? null,
    }));
  }, [chartData]);

  const unitSuffix = yAxisLabel === "Value" ? "" : ` ${yAxisLabel}`;

  return (
    <div className="bg-white p-4 rounded-lg shadow h-72 md:h-80 flex flex-col">
      {title && (
        <h3 className="text-base font-semibold text-center text-[#333] mb-3">
          {title}
        </h3>
      )}
      <div className="flex-1 min-h-0">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={data} margin={{ top: 8, right: 16, bottom: 20, left: 8 }}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} />
            <XAxis
              dataKey="label"
              tick={{ fontSize: 12, fill: "#666" }}
              label={{
                value: "Thời gian (Giờ trong ngày)",
                position: "insideBottom",
                offset: -12,
                fontSize: 12,
                fill: "#666",
              }}
            />
            <YAxis
              tick={{ fontSize: 12, fill: "#666" }}
              label={{
                value: yAxisLabel,
                angle: -90,
                position: "insideLeft",
                fontSize: 13,
                fill: "#666",
              }}
            />
            <Tooltip
              formatter={(value) => [
                value === null || value === undefined ? "—" : `${value}${unitSuffix}`,
                title || "Giá trị",
              ]}
            />
            <Line
              type="monotone"
              dataKey="value"
              name={title}
              stroke={lineColor}
              strokeWidth={2}
              dot={{ r: 3, fill: lineColor }}
              activeDot={{ r: 5 }}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
};

export default SensorChart;
