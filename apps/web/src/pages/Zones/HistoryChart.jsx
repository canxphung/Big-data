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
  const hasBand = points.some((p) => p.max !== null && p.max !== p.min);

  return (
    <div className="rounded-xl border border-gray-200 bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
        <h3 className="font-semibold text-gray-700">
          Lịch sử: {definition?.label || sensorType}
          <span className="ml-2 text-xs font-normal text-gray-400">
            {data ? `${data.items.length.toLocaleString('vi-VN')} ${range.source === 'raw' ? 'điểm' : 'cửa sổ 1 phút'}`
              + (data.truncated ? ' (đã cắt bớt)' : '') : ''}
          </span>
        </h3>
        <div className="flex flex-wrap items-center gap-1">
          {RANGES.map((r) => (
            <button key={r.key} type="button" aria-pressed={rangeKey === r.key} onClick={() => setRangeKey(r.key)}
              className={`text-xs rounded-md px-2.5 py-1 border ${rangeKey === r.key
                ? 'bg-indigo-600 text-white border-indigo-600' : 'bg-white text-gray-600 border-gray-300 hover:bg-gray-50'}`}>
              {r.label}
            </button>
          ))}
          <button type="button" onClick={refresh} title="Tải lại" aria-label="Tải lại biểu đồ lịch sử" className="ml-1 p-1.5 rounded-md text-gray-500 hover:bg-gray-100">
            <RefreshCw size={14} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
          </button>
        </div>
      </div>

      <div className="h-72">
        {error && !data ? (
          <div className="h-full flex flex-col items-center justify-center text-red-600 text-sm gap-2">
            <AlertTriangle size={22} /> {errorMessage(error)}
          </div>
        ) : loading && !data ? (
          <div className="h-full flex items-center justify-center">
            <div className="animate-spin rounded-full h-8 w-8 border-t-2 border-b-2 border-indigo-500" />
          </div>
        ) : points.length === 0 ? (
          <div className="h-full flex items-center justify-center text-sm text-gray-400">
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
                  fill={CHART_SERIES.normalBand} fillOpacity={0.07} ifOverflow="hidden" />
              )}
              <Tooltip labelFormatter={formatFull}
                formatter={(value, name) => [
                  Array.isArray(value) ? value.map((v) => formatValue(sensorType, v)).join(' – ') : formatValue(sensorType, value),
                  name === 'avg' ? `Trung bình (${data.unit})` : `Min – max (${data.unit})`]} />
              {hasBand && (
                <Area dataKey={(p) => (p.min === null ? null : [p.min, p.max])} name="range" stroke="none" fill={CHART_SERIES.primaryBand} fillOpacity={0.12}
                  isAnimationActive={false} />
              )}
              <Line dataKey="avg" name="avg" stroke={CHART_SERIES.primary} strokeWidth={1.75} dot={false} isAnimationActive={false} />
            </ComposedChart>
          </ResponsiveContainer>
        )}
      </div>
      <p className="mt-2 text-[11px] text-gray-400">
        {range.source === 'raw' ? 'Nguồn: điểm đo thô.' : 'Nguồn: tổng hợp 1 phút đã chốt (trễ khoảng 3 phút).'}
        {rule ? ` Vùng xanh: khoảng bình thường theo catalog (${rule.normal_min ?? '−∞'} – ${rule.normal_max ?? '+∞'} ${definition.unit}).` : ''}
        {data && error ? ` Lần tải gần nhất lỗi: ${errorMessage(error)}` : ''}
      </p>
    </div>
  );
};

export default HistoryChart;
