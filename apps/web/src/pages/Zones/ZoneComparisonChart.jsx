// src/pages/Zones/ZoneComparisonChart.jsx
// So sánh các zone của một nhà kính theo trung bình 1 phút (/bigdata/aggregates, Spark Q3, chỉ cửa sổ đã chốt).
// Một request cho mọi zone; mỗi phút một dòng, mỗi zone một đường. Phút thiếu dữ liệu để trống (đường đứt), không nối.
import React, { useCallback, useMemo, useState } from 'react';
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { AlertTriangle } from 'lucide-react';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getAggregates } from '../../utils/bigdataService';
import { formatValue, timeFormatter } from './zoneFormat';
import { CHART_UI, zoneSeriesStroke } from '../../utils/chartTheme';

const RANGES = [
  { key: '6h', label: '6 giờ', ms: 6 * 3600e3 },
  { key: '24h', label: '24 giờ', ms: 24 * 3600e3 },
];
const GAP_MS = 5 * 60e3; // khoảng trống dài hơn 5 phút: mọi đường đứt
const GREENHOUSE_KEY = 'nha_kinh';

function pivot(items) {
  const rows = new Map();
  const series = new Set();
  for (const w of items) {
    const t = Date.parse(w.window_start);
    const key = w.zone_id || GREENHOUSE_KEY;
    series.add(key);
    const row = rows.get(t) || { t };
    row[key] = w.avg;
    rows.set(t, row);
  }
  const sorted = [...rows.values()].sort((a, b) => a.t - b.t);
  const out = [];
  sorted.forEach((row, i) => {
    if (i > 0 && row.t - sorted[i - 1].t > GAP_MS) out.push({ t: (row.t + sorted[i - 1].t) / 2 });
    out.push(row);
  });
  const order = (k) => (k === GREENHOUSE_KEY ? -1 : Number(k.slice(1)) || 0);
  return { rows: out, series: [...series].sort((a, b) => order(a) - order(b)) };
}

const ZoneComparisonChart = ({ gh, sensorType, definition, timeZone }) => {
  const [rangeKey, setRangeKey] = useState('6h');
  const range = RANGES.find((r) => r.key === rangeKey);
  const fetcher = useCallback((signal) => {
    const to = new Date();
    return getAggregates({ gh, sensorType, from: new Date(to.getTime() - range.ms), to, signal });
  }, [gh, sensorType, range.ms]);
  const { data, error, loading } = usePolling(fetcher, 60000, [gh, sensorType, rangeKey]);

  const { rows, series } = useMemo(() => (data ? pivot(data.items) : { rows: [], series: [] }), [data]);
  const formatTick = useMemo(() => timeFormatter(timeZone, range.ms > 6 * 3600e3), [timeZone, range.ms]);
  const formatFull = useMemo(() => timeFormatter(timeZone), [timeZone]);
  const label = (key) => (key === GREENHOUSE_KEY ? 'Nhà kính' : `Zone ${key}`);

  return (
    <div className="rounded-xl border border-border bg-surface p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-ink">
          So sánh các zone của {gh}: {definition?.label || sensorType}
          <span className="ml-2 text-xs font-normal text-ink-subtle">trung bình 1 phút</span>
        </h3>
        <div className="inline-flex rounded-lg border border-border bg-surface-muted p-0.5">
          {RANGES.map((r) => (
            <button key={r.key} type="button" aria-pressed={rangeKey === r.key} onClick={() => setRangeKey(r.key)}
              className={`rounded-md px-2.5 py-1 text-xs font-semibold transition-colors ${rangeKey === r.key
                ? 'bg-brand-700 text-white' : 'text-ink-muted hover:text-ink'}`}>
              {r.label}
            </button>
          ))}
        </div>
      </div>
      <div className="h-64">
        {error && !data ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 text-sm text-status-critical-text">
            <AlertTriangle size={22} /> {errorMessage(error)}
          </div>
        ) : loading && !data ? (
          <div className="flex h-full items-center justify-center">
            <div className="h-8 w-8 animate-spin rounded-full border-b-2 border-t-2 border-brand-700" />
          </div>
        ) : rows.length === 0 ? (
          <div className="flex h-full items-center justify-center text-sm text-ink-subtle">
            Chưa có cửa sổ đã chốt trong {range.label} qua
          </div>
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={rows} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke={CHART_UI.grid} />
              <XAxis dataKey="t" type="number" scale="time" domain={['dataMin', 'dataMax']} tickFormatter={formatTick}
                tick={{ fontSize: 11, fill: CHART_UI.axisText }} minTickGap={40} />
              <YAxis tick={{ fontSize: 11, fill: CHART_UI.axisText }} width={48} domain={['auto', 'auto']}
                tickFormatter={(v) => formatValue(sensorType, v)} />
              <Tooltip
                cursor={{ stroke: CHART_UI.cursor, strokeDasharray: '3 3' }}
                labelFormatter={formatFull}
                formatter={(value, name) => [`${formatValue(sensorType, value)} ${data.unit}`, label(name)]}
              />
              <Legend formatter={label} wrapperStyle={{ fontSize: 12 }} />
              {series.map((key, i) => {
                const lineStyle = zoneSeriesStroke(i);
                return (
                  <Line key={key} dataKey={key} name={key} stroke={lineStyle.color} strokeWidth={lineStyle.width}
                    dot={false} isAnimationActive={false} />
                );
              })}
            </LineChart>
          </ResponsiveContainer>
        )}
      </div>
      <p className="mt-2 text-[11px] text-gray-400">
        Nguồn: tổng hợp 1 phút đã chốt (trễ khoảng 3 phút), mỗi bản tin đếm một lần.
        {data && error ? ` Lần tải gần nhất lỗi: ${errorMessage(error)}` : ''}
      </p>
    </div>
  );
};

export default ZoneComparisonChart;
