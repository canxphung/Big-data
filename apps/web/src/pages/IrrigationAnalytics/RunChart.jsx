import React, { useMemo } from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceArea,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { formatDateTime, number } from "../../utils/irrigationAnalyticsFormat";

export default function RunChart({ run, timeZone }) {
  const data = useMemo(() => {
    const byTime = new Map();
    for (const point of run.moisture_points || []) {
      const time = Date.parse(point.event_time);
      byTime.set(time, { ...byTime.get(time), time, moisture: point.value });
    }
    for (const point of run.flow_points || []) {
      const time = Date.parse(point.event_time);
      byTime.set(time, { ...byTime.get(time), time, flow: point.value });
    }
    return [...byTime.values()].sort((a, b) => a.time - b.time);
  }, [run]);
  const tickFormatter = useMemo(
    () => new Intl.DateTimeFormat("vi-VN", { timeZone, hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }),
    [timeZone],
  );
  const tick = (value) => tickFormatter.format(new Date(value));
  const domain = useMemo(() => {
    const stamps = data.map((item) => item.time);
    for (const candidate of [run.before_window?.start, run.after_window?.end, run.started_at, run.stopped_at]) {
      const parsed = candidate ? Date.parse(candidate) : NaN;
      if (Number.isFinite(parsed)) stamps.push(parsed);
    }
    if (!stamps.length) return ["dataMin", "dataMax"];
    return [Math.min(...stamps), Math.max(...stamps)];
  }, [data, run]);
  if (!data.length) return <p className="rounded-lg bg-surface-muted px-4 py-6 text-center text-sm text-ink-muted">Không còn số đo chi tiết trong khoảng này.</p>;
  return (
    <figure>
      <div role="img" aria-label={`Số đo gốc lần tưới ${run.run_id}`} className="h-[320px] w-full">
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={data} margin={{ top: 16, right: 4, bottom: 4, left: 0 }}>
            <CartesianGrid stroke="#e2e8f0" strokeDasharray="3 5" vertical={false} />
            <XAxis dataKey="time" type="number" domain={domain} tickFormatter={tick} tick={{ fontSize: 11, fill: "#64748b" }} minTickGap={28} />
            <YAxis yAxisId="moisture" domain={[0, 100]} unit="%" tick={{ fontSize: 11, fill: "#0f766e" }} width={42} />
            <YAxis yAxisId="flow" orientation="right" domain={[0, "auto"]} unit=" L/p" tick={{ fontSize: 11, fill: "#0369a1" }} width={54} />
            <Tooltip labelFormatter={(value) => formatDateTime(new Date(value).toISOString(), timeZone)} formatter={(value, name) => name === "moisture" ? [`${number(value)}%`, "Độ ẩm đất"] : [`${number(value)} L/phút`, "Lưu lượng"]} />
            {run.before_window && <ReferenceArea yAxisId="moisture" x1={Date.parse(run.before_window.start)} x2={Date.parse(run.before_window.end)} fill="#0f766e" fillOpacity={0.09} />}
            {run.after_window && <ReferenceArea yAxisId="moisture" x1={Date.parse(run.after_window.start)} x2={Date.parse(run.after_window.end)} fill="#0f766e" fillOpacity={0.09} />}
            {run.started_at && run.stopped_at && <ReferenceArea yAxisId="moisture" x1={Date.parse(run.started_at)} x2={Date.parse(run.stopped_at)} fill="#0369a1" fillOpacity={0.07} />}
            <Area yAxisId="flow" type="stepAfter" dataKey="flow" stroke="#0369a1" fill="#7dd3fc" fillOpacity={0.45} isAnimationActive={false} connectNulls={false} />
            <Line yAxisId="moisture" type="linear" dataKey="moisture" stroke="#0f766e" strokeWidth={2.5} dot={{ r: 2, fill: "#0f766e" }} isAnimationActive={false} connectNulls={false} />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <figcaption className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-muted">
        <span><i className="mr-1.5 inline-block h-2.5 w-2.5 bg-brand-700/20" />Cửa sổ độ ẩm trước/sau</span>
        <span><i className="mr-1.5 inline-block h-2.5 w-2.5 bg-accent-100" />Khoảng bơm chạy và lưu lượng (L/phút)</span>
        <span><i className="mr-1.5 inline-block h-0.5 w-4 bg-brand-700 align-middle" />Độ ẩm đất (%)</span>
      </figcaption>
    </figure>
  );
}
