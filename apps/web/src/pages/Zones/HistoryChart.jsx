// src/pages/Zones/HistoryChart.jsx
// Lịch sử một cảm biến từ Cassandra (/bigdata/readings, Spark Q2): đọc hết các trang, giảm mẫu, vẽ
// đường trung bình kèm dải min–max và khoảng "bình thường" theo catalog.
import React, { useCallback, useMemo, useState } from 'react';
import { Area, CartesianGrid, ComposedChart, Line, ReferenceArea, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { AlertTriangle, RefreshCw } from 'lucide-react';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getReadings } from '../../utils/bigdataService';
import { downsample, formatValue, timeFormatter } from './zoneFormat';

const RANGES = [
  { key: '1h', label: '1 giờ', ms: 3600e3 },
  { key: '6h', label: '6 giờ', ms: 6 * 3600e3 },
  { key: '24h', label: '24 giờ', ms: 24 * 3600e3 },
];

const HistoryChart = ({ gh, zone, sensorType, definition, timeZone }) => {
  const [rangeKey, setRangeKey] = useState('1h');
  const range = RANGES.find((r) => r.key === rangeKey);

  const fetcher = useCallback((signal) => {
    const to = new Date();
    return getReadings({ gh, zone, sensorType, from: new Date(to.getTime() - range.ms), to, signal });
  }, [gh, zone, sensorType, range.ms]);
  const { data, error, loading, refresh } = usePolling(fetcher, 60000, [gh, zone, sensorType, rangeKey]);

  const points = useMemo(() => (data && data.items.length ? downsample(data.items) : []), [data]);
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
            {data ? `${data.items.length.toLocaleString('vi-VN')} điểm${data.truncated ? ' (đã cắt bớt)' : ''}` : ''}
          </span>
        </h3>
        <div className="flex items-center gap-1">
          {RANGES.map((r) => (
            <button key={r.key} type="button" onClick={() => setRangeKey(r.key)}
              className={`text-xs rounded-md px-2.5 py-1 border ${rangeKey === r.key
                ? 'bg-indigo-600 text-white border-indigo-600' : 'bg-white text-gray-600 border-gray-300 hover:bg-gray-50'}`}>
              {r.label}
            </button>
          ))}
          <button type="button" onClick={refresh} title="Tải lại" className="ml-1 p-1.5 rounded-md text-gray-500 hover:bg-gray-100">
            <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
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
              <CartesianGrid strokeDasharray="3 3" stroke="#e5e7eb" />
              <XAxis dataKey="t" type="number" scale="time" domain={['dataMin', 'dataMax']} tickFormatter={formatTick}
                tick={{ fontSize: 11, fill: '#6b7280' }} minTickGap={40} />
              <YAxis tick={{ fontSize: 11, fill: '#6b7280' }} width={48} domain={['auto', 'auto']}
                tickFormatter={(v) => formatValue(sensorType, v)} />
              {rule && (rule.normal_min !== null || rule.normal_max !== null) && (
                <ReferenceArea y1={rule.normal_min ?? undefined} y2={rule.normal_max ?? undefined}
                  fill="#10b981" fillOpacity={0.07} ifOverflow="hidden" />
              )}
              <Tooltip labelFormatter={formatFull}
                formatter={(value, name) => [
                  Array.isArray(value) ? value.map((v) => formatValue(sensorType, v)).join(' – ') : formatValue(sensorType, value),
                  name === 'avg' ? `Trung bình (${data.unit})` : `Min – max (${data.unit})`]} />
              {hasBand && (
                <Area dataKey={(p) => (p.min === null ? null : [p.min, p.max])} name="range" stroke="none" fill="#6366f1" fillOpacity={0.12}
                  isAnimationActive={false} />
              )}
              <Line dataKey="avg" name="avg" stroke="#4f46e5" strokeWidth={1.75} dot={false} isAnimationActive={false} />
            </ComposedChart>
          </ResponsiveContainer>
        )}
      </div>
      {rule && (
        <p className="mt-2 text-[11px] text-gray-400">
          Vùng xanh: khoảng bình thường theo catalog ({rule.normal_min ?? '−∞'} – {rule.normal_max ?? '+∞'} {definition.unit}).
          {data && error ? ` Lần tải gần nhất lỗi: ${errorMessage(error)}` : ''}
        </p>
      )}
    </div>
  );
};

export default HistoryChart;
