// src/pages/Zones/HistoryChart.jsx
// Lịch sử một cảm biến của zone: 1–6 giờ từ điểm đo thô (/bigdata/readings, Spark Q2), 24 giờ–7 ngày từ cửa sổ 1 phút
// đã chốt (/bigdata/aggregates, Spark Q3) để không kéo hàng chục nghìn điểm thô về trình duyệt. Vẽ đường trung bình
// kèm dải min–max và khoảng "bình thường" theo catalog.
import React, { useCallback, useMemo, useState } from 'react';
import { Area, CartesianGrid, ComposedChart, Line, ReferenceArea, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { AlertTriangle, RefreshCw } from 'lucide-react';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getAggregates, getReadings } from '../../utils/bigdataService';
import { bucketizeAggregates, downsample, formatValue, timeFormatter } from './zoneFormat';
import { trend, number } from '../../utils/analytics';
import { CHART_SERIES, CHART_UI } from '../../utils/chartTheme';

const RANGES = [
  { key: '1h', label: '1 giờ', ms: 3600e3, source: 'raw' },
  { key: '6h', label: '6 giờ', ms: 6 * 3600e3, source: 'raw' },
  { key: '24h', label: '24 giờ', ms: 24 * 3600e3, source: 'agg' },
  { key: '7d', label: '7 ngày', ms: 7 * 24 * 3600e3, source: 'agg' },
];

const HistoryChart = ({ gh, zone, sensorType, definition, timeZone }) => {
  const [rangeKey, setRangeKey] = useState('1h');
  const range = RANGES.find((r) => r.key === rangeKey);

  const fetcher = useCallback((signal) => {
    const to = new Date();
    const from = new Date(to.getTime() - range.ms);
    return range.source === 'raw'
      ? getReadings({ gh, zone, sensorType, from, to, signal })
      : getAggregates({ gh, zone, sensorType, from, to, signal });
  }, [gh, zone, sensorType, range.ms, range.source]);
  const { data, error, loading, refresh } = usePolling(fetcher, 60000, [gh, zone, sensorType, rangeKey]);

  const points = useMemo(() => {
    if (!data || !data.items.length) return [];
    return range.source === 'raw' ? downsample(data.items) : bucketizeAggregates(data.items);
  }, [data, range.source]);
  const formatTick = useMemo(() => timeFormatter(timeZone, range.ms > 6 * 3600e3), [timeZone, range.ms]);
  const formatFull = useMemo(() => timeFormatter(timeZone), [timeZone]);
  const rule = definition?.status_rule?.type === 'static' ? definition.status_rule : null;
  const delta = data ? trend(data.items, range.source === 'raw') : null;
  const hasBand = points.some((p) => p.max !== null && p.max !== p.min);

  return (
    <div className="rounded-xl border border-border bg-surface p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-ink">
          Lịch sử: {definition?.label || sensorType}
          <span className="ml-2 text-xs font-normal text-ink-subtle tabular-nums">
            {data ? `${data.items.length.toLocaleString('vi-VN')} ${range.source === 'raw' ? 'điểm' : 'cửa sổ 1 phút'}`
              + (data.truncated ? ' (đã cắt bớt)' : '') : ''}
          </span>
        </h3>
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="inline-flex rounded-lg border border-border bg-surface-muted p-0.5">
            {RANGES.map((r) => (
              <button key={r.key} type="button" aria-pressed={rangeKey === r.key} onClick={() => setRangeKey(r.key)}
                className={`rounded-md px-2.5 py-1 text-xs font-semibold transition-colors ${rangeKey === r.key
                  ? 'bg-brand-700 text-white' : 'text-ink-muted hover:text-ink'}`}>
                {r.label}
              </button>
            ))}
          </div>
          <button type="button" onClick={refresh} title="Tải lại" aria-label="Tải lại biểu đồ lịch sử" className="rounded-md p-1.5 text-ink-subtle hover:bg-surface-muted hover:text-ink">
            <RefreshCw size={14} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
          </button>
        </div>
      </div>

      {delta !== null && (
        <p className="mb-2 text-xs text-ink-muted">
          <strong className="mr-2 text-brand-800">
            {Math.abs(delta) < 0.005 ? 'Gần như không đổi' : (delta > 0 ? '↗ Tăng ' : '↘ Giảm ') + number(Math.abs(delta)) + ' ' + (data.unit === '%' ? 'điểm %' : data.unit)}
          </strong>
          So trung bình 10% mẫu cuối với 10% mẫu đầu của dữ liệu đã tải.
        </p>
      )}
      <div className="h-72">
        {error && !data ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 text-sm text-status-critical-text">
            <AlertTriangle size={22} /> {errorMessage(error)}
          </div>
        ) : loading && !data ? (
          <div className="flex h-full items-center justify-center">
            <div className="h-8 w-8 animate-spin rounded-full border-b-2 border-t-2 border-brand-700" />
          </div>
        ) : points.length === 0 ? (
          <div className="flex h-full items-center justify-center text-sm text-ink-subtle">
            Không có dữ liệu trong {range.label} qua
          </div>
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={points} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke={CHART_UI.grid} />
              <XAxis dataKey="t" type="number" scale="time" domain={['dataMin', 'dataMax']} tickFormatter={formatTick}
                tick={{ fontSize: 11, fill: CHART_UI.axisText }} minTickGap={40} />
              <YAxis tick={{ fontSize: 11, fill: CHART_UI.axisText }} width={48} domain={['auto', 'auto']}
                tickFormatter={(v) => formatValue(sensorType, v)} />
              {rule && (rule.normal_min !== null || rule.normal_max !== null) && (
                <ReferenceArea y1={rule.normal_min ?? undefined} y2={rule.normal_max ?? undefined}
                  fill={CHART_SERIES.normalBand} fillOpacity={0.9} ifOverflow="hidden" />
              )}
              <Tooltip
                cursor={{ stroke: CHART_UI.cursor, strokeDasharray: '3 3' }}
                labelFormatter={formatFull}
                formatter={(value, name) => [
                  Array.isArray(value) ? value.map((v) => formatValue(sensorType, v)).join(' – ') : formatValue(sensorType, value),
                  name === 'avg' ? `Trung bình (${data.unit})` : `Min – max (${data.unit})`]} />
              {hasBand && (
                <Area dataKey={(p) => (p.min === null ? null : [p.min, p.max])} name="range" stroke="none" fill={CHART_SERIES.primaryBand} fillOpacity={0.14}
                  isAnimationActive={false} />
              )}
              <Line dataKey="avg" name="avg" stroke={CHART_SERIES.primary} strokeWidth={2} dot={false} isAnimationActive={false} />
            </ComposedChart>
          </ResponsiveContainer>
        )}
      </div>
      <p className="mt-2 text-[11px] text-ink-subtle">
        {range.source === 'raw' ? 'Nguồn: điểm đo thô.' : 'Nguồn: tổng hợp 1 phút đã chốt (trễ khoảng 3 phút).'}
        {rule ? ` Vùng xanh: khoảng bình thường theo catalog (${rule.normal_min ?? '−∞'} – ${rule.normal_max ?? '+∞'} ${definition.unit}).` : ''}
        {data && error ? ` Lần tải gần nhất lỗi: ${errorMessage(error)}` : ''}
      </p>
    </div>
  );
};

export default HistoryChart;
