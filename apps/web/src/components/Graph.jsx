// src/components/Graph.jsx
import React, { useEffect, useState } from "react";
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
} from "recharts";
import { CHART_SERIES, CHART_UI } from "../utils/chartTheme";

const formatTick = (v) => (Number.isFinite(v) ? Number(v).toFixed(1) : "");

const Graph = ({ data, title = "Biểu đồ cảm biến" }) => {
  const [isCompact, setIsCompact] = useState(
    () => typeof window !== "undefined" && window.matchMedia("(max-width: 639px)").matches
  );

  useEffect(() => {
    const mq = window.matchMedia("(max-width: 639px)");
    const update = () => setIsCompact(mq.matches);
    update();
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);

  if (!data || data.length === 0) {
    return (
      <div className="w-full h-[360px] bg-surface rounded-xl shadow p-4 flex items-center justify-center">
        <p className="text-ink-subtle">Không có dữ liệu để hiển thị biểu đồ.</p>
      </div>
    );
  }

  return (
    <div className="w-full h-[360px] bg-surface rounded-xl shadow p-2 sm:p-4">
      {title && (
        <h2 className="text-lg font-semibold mb-2 text-center text-ink">
          {title}
        </h2>
      )}
      <ResponsiveContainer width="100%" height={title ? "85%" : "100%"}>
        <LineChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke={CHART_UI.grid} />
          <XAxis dataKey="time" tick={{ fontSize: 11, fill: CHART_UI.axisText }} minTickGap={35} />
          <YAxis
            yAxisId="left"
            orientation="left"
            stroke={CHART_SERIES.soil}
            width={36}
            tick={{ fontSize: 11 }}
            tickFormatter={formatTick}
          />
          <YAxis
            yAxisId="middle"
            orientation="right"
            stroke={CHART_SERIES.temperature}
            width={40}
            tick={{ fontSize: 11 }}
            tickFormatter={formatTick}
            domain={["dataMin - 2", "dataMax + 2"]}
          />
          <YAxis
            yAxisId="right"
            orientation="right"
            stroke={CHART_SERIES.humidity}
            width={40}
            hide={isCompact}
            tick={{ fontSize: 11 }}
            tickFormatter={formatTick}
            domain={["dataMin - 5", "dataMax + 5"]}
          />
          <Tooltip />
          <Legend wrapperStyle={{ fontSize: 12 }} />
          <Line
            yAxisId="left"
            type="monotone"
            dataKey="soil"
            name="Độ ẩm đất (%)"
            stroke={CHART_SERIES.soil}
            strokeWidth={2}
            dot={false}
          />
          <Line
            yAxisId="middle"
            type="monotone"
            dataKey="temp"
            name="Nhiệt độ (°C)"
            stroke={CHART_SERIES.temperature}
            strokeWidth={2}
            dot={false}
          />
          <Line
            yAxisId="right"
            type="monotone"
            dataKey="humidity"
            name="Độ ẩm KK (%)"
            stroke={CHART_SERIES.humidity}
            strokeWidth={2}
            dot={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
};

export default Graph;
