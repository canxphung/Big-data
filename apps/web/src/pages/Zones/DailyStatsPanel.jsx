// src/pages/Zones/DailyStatsPanel.jsx
// Thống kê 7 ngày của một cảm biến trong zone (/bigdata/daily-stats, batch B1). Ngày theo giờ địa phương của nhà
// kính; hôm nay là số tạm, job tính lại mỗi 15 phút. "Đủ dữ liệu" = số bản nhận được / số bản kỳ vọng theo chu kỳ
// của catalog, vẽ thành thanh đo (màu theo mức đủ, luôn kèm con số).
import React, { useCallback, useMemo } from 'react';
import { AlertTriangle, CalendarDays } from 'lucide-react';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getDailyStats } from '../../utils/bigdataService';
import { formatValue, timeFormatter } from './zoneFormat';

const REFRESH_MS = 5 * 60e3;
const DAYS = 7;

const dayFormat = new Intl.DateTimeFormat('vi-VN', { timeZone: 'UTC', weekday: 'short', day: '2-digit', month: '2-digit' });
const formatDay = (iso) => {
  const [y, m, d] = iso.split('-').map(Number);
  return dayFormat.format(new Date(Date.UTC(y, m - 1, d)));
};
const pct = (ratio) => (ratio === null || ratio === undefined ? '—'
  : `${(ratio * 100).toLocaleString('vi-VN', { maximumFractionDigits: 1 })}%`);

// Mức đủ dữ liệu: nền thanh là sắc nhạt của cùng màu với phần tô.
function completenessTone(ratio) {
  if (ratio === null || ratio === undefined) return { fill: 'bg-gray-300', track: 'bg-gray-100', label: 'Không rõ' };
  if (ratio >= 0.95) return { fill: 'bg-emerald-500', track: 'bg-emerald-100', label: 'Đủ' };
  if (ratio >= 0.7) return { fill: 'bg-amber-500', track: 'bg-amber-100', label: 'Thiếu một phần' };
  return { fill: 'bg-red-500', track: 'bg-red-100', label: 'Thiếu nhiều' };
}

const DailyStatsPanel = ({ gh, zone, sensorType, definition, timeZone }) => {
  const greenhouseScope = definition?.scope === 'greenhouse';
  const fetcher = useCallback((signal) => getDailyStats({ gh, zone, sensorType, days: DAYS, signal }),
    [gh, zone, sensorType]);
  const { data, error, loading } = usePolling(fetcher, REFRESH_MS, [gh, zone, sensorType]);
  const formatTime = useMemo(() => timeFormatter(timeZone, true), [timeZone]);
  const rows = data?.stats || [];

  return (
    <div className="rounded-xl border border-gray-200 bg-white p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 font-semibold text-gray-700">
          <CalendarDays size={18} className="text-indigo-500" />
          Thống kê theo ngày: {definition?.label || sensorType}
          <span className="text-xs font-normal text-gray-400">
            {greenhouseScope ? `cả nhà kính ${gh}` : `${gh} / ${zone}`} · {DAYS} ngày gần nhất
          </span>
        </h3>
      </div>

      {error && !data ? (
        <div className="flex items-center gap-2 py-6 text-sm text-red-600"><AlertTriangle size={18} /> {errorMessage(error)}</div>
      ) : loading && !data ? (
        <div className="flex justify-center py-6">
          <div className="h-7 w-7 animate-spin rounded-full border-b-2 border-t-2 border-indigo-500" />
        </div>
      ) : rows.length === 0 ? (
        <p className="py-6 text-center text-sm text-gray-400">
          Chưa có thống kê ngày cho cảm biến này. Job B1 tính hôm nay mỗi 15 phút.
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="min-w-full text-sm">
            <thead className="text-left text-xs text-gray-500">
              <tr className="border-b border-gray-100">
                <th className="py-2 pr-3 font-medium">Ngày</th>
                <th className="px-3 py-2 font-medium">Đủ dữ liệu</th>
                <th className="px-2 py-2 text-right font-medium">Min</th>
                <th className="px-2 py-2 text-right font-medium">Trung bình</th>
                <th className="px-2 py-2 text-right font-medium">Max</th>
                <th className="px-2 py-2 text-right font-medium">P95</th>
                <th className="py-2 pl-2 text-right font-medium">Trong ngưỡng</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-50 tabular-nums">
              {rows.map((s) => {
                const tone = completenessTone(s.completeness);
                return (
                  <tr key={`${s.day}/${s.zone_id}`}>
                    <td className="whitespace-nowrap py-2 pr-3 text-gray-700">
                      {formatDay(s.day)}
                      {s.is_partial && (
                        <div className="text-[11px] text-gray-400">số tạm, tính lúc {formatTime(s.computed_at)}</div>
                      )}
                    </td>
                    <td className="min-w-[13rem] px-3 py-2">
                      <div className="flex items-center gap-2">
                        <div className={`h-2 flex-1 rounded-full ${tone.track}`} role="meter" aria-label={tone.label}
                          aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round((s.completeness ?? 0) * 100)}>
                          <div className={`h-2 rounded-full ${tone.fill}`}
                            style={{ width: `${Math.min(100, (s.completeness ?? 0) * 100)}%` }} />
                        </div>
                        <span className="w-14 text-right font-medium text-gray-700">{pct(s.completeness)}</span>
                      </div>
                      <div className="mt-0.5 text-[11px] text-gray-400">
                        {s.count.toLocaleString('vi-VN')} / {s.expected_count.toLocaleString('vi-VN')} bản
                      </div>
                    </td>
                    <td className="px-2 py-2 text-right text-gray-700">{formatValue(sensorType, s.min)}</td>
                    <td className="px-2 py-2 text-right text-gray-700">{formatValue(sensorType, s.avg)}</td>
                    <td className="px-2 py-2 text-right text-gray-700">{formatValue(sensorType, s.max)}</td>
                    <td className="px-2 py-2 text-right text-gray-700">{formatValue(sensorType, s.p95)}</td>
                    <td className="py-2 pl-2 text-right text-gray-700">{pct(s.pct_in_range)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {data && (
        <p className="mt-2 text-[11px] text-gray-400">
          Đơn vị {data.unit}. Nguồn: batch B1 từ silver trên HDFS (dataset {data.dataset}), ngày theo giờ {data.timezone}.
          Đủ dữ liệu = số bản nhận được / số bản kỳ vọng với chu kỳ {data.period_s} s; thiếu khi thiết bị mất kết nối hoặc
          pipeline dừng. Trong ngưỡng = tỷ lệ bản ghi ở mức bình thường theo catalog.
          {error ? ` Lần tải gần nhất lỗi: ${errorMessage(error)}` : ''}
        </p>
      )}
    </div>
  );
};

export default DailyStatsPanel;
