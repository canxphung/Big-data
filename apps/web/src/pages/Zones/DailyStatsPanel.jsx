// src/pages/Zones/DailyStatsPanel.jsx
// Thống kê theo ngày của một cảm biến trong zone (/bigdata/daily-stats, batch B1). Ngày theo giờ địa phương của nhà
// kính; hôm nay là số tạm, job tính lại mỗi 15 phút. "Đủ dữ liệu" = số bản nhận được / số bản kỳ vọng theo chu kỳ
// của catalog, vẽ thành thanh đo (màu theo mức đủ, luôn kèm con số).
import React, { useCallback, useMemo, useState } from 'react';
import { AlertTriangle, CalendarDays } from 'lucide-react';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getDailyStats } from '../../utils/bigdataService';
import { formatValue, timeFormatter } from './zoneFormat';

import DailySummary from '../Reports/DailySummary';
import { Select } from '../../components/ui/Field';
import { number, observedLitres } from '../../utils/analytics';

const REFRESH_MS = 5 * 60e3;


const dayFormat = new Intl.DateTimeFormat('vi-VN', { timeZone: 'UTC', weekday: 'short', day: '2-digit', month: '2-digit' });
const formatDay = (iso) => {
  const [y, m, d] = iso.split('-').map(Number);
  return dayFormat.format(new Date(Date.UTC(y, m - 1, d)));
};
const pct = (ratio) => (ratio === null || ratio === undefined ? '—'
  : `${(ratio * 100).toLocaleString('vi-VN', { maximumFractionDigits: 1 })}%`);

// Mức đủ dữ liệu: nền thanh là sắc nhạt của cùng màu với phần tô.
function completenessTone(ratio) {
  if (ratio === null || ratio === undefined) return { fill: 'bg-status-stale', track: 'bg-surface-muted', label: 'Chưa có' };
  if (ratio >= 0.95) return { fill: 'bg-status-ok', track: 'bg-status-ok-bg', label: 'Đủ' };
  if (ratio >= 0.7) return { fill: 'bg-status-warning', track: 'bg-status-warning-bg', label: 'Thiếu một phần' };
  return { fill: 'bg-status-critical', track: 'bg-status-critical-bg', label: 'Thiếu nhiều' };
}

const DailyStatsPanel = ({ gh, zone, sensorType, definition, timeZone, range, onRange, revision = 0 }) => {
  const [localDays, setLocalDays] = useState(7);
  const days = range ?? localDays;
  const flow = sensorType === 'water_flow';
  const greenhouseScope = definition?.scope === 'greenhouse';
  const fetcher = useCallback((signal) => getDailyStats({ gh, zone, sensorType, days, signal }),
    [gh, zone, sensorType, days]);
  const { data, error, loading } = usePolling(fetcher, REFRESH_MS, [gh, zone, sensorType, days, revision]);
  const formatTime = useMemo(() => timeFormatter(timeZone, true), [timeZone]);
  const rows = data?.stats || [];

  return (
    <div className="rounded-xl border border-border bg-surface p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex flex-wrap items-center gap-2 font-semibold text-ink">
          <CalendarDays size={18} className="text-brand-700" aria-hidden="true" />
          Thống kê theo ngày: {definition?.label || sensorType}
          <span className="text-xs font-normal text-ink-subtle">
            {greenhouseScope ? `cả nhà kính ${gh}` : `${gh} / ${zone}`}
          </span>
        </h3>
        <div>
          <Select aria-label="Khoảng thống kê" value={days} onChange={e => (onRange || setLocalDays)(Number(e.target.value))}>
            {[7, 30, 90].map(n => <option key={n} value={n}>{n} ngày gần nhất</option>)}
          </Select>
        </div>
      </div>

      {rows.length > 0 && <DailySummary data={data} label={definition?.label || sensorType} />}
      {error && !data ? (
        <div className="flex items-center gap-2 py-6 text-sm text-status-critical-text"><AlertTriangle size={18} /> {errorMessage(error)}</div>
      ) : loading && !data ? (
        <div className="flex justify-center py-6">
          <div className="h-7 w-7 animate-spin rounded-full border-b-2 border-t-2 border-brand-700" />
        </div>
      ) : rows.length === 0 ? (
        <p className="py-6 text-center text-sm text-ink-subtle">
          Chưa có thống kê ngày cho cảm biến này. Job B1 tính hôm nay mỗi 15 phút.
        </p>
      ) : (
        <div className="max-h-96 overflow-auto">
          <table className="min-w-full text-sm">
            <thead className="sticky top-0 bg-surface-muted text-left text-xs text-ink-muted">
              <tr className="border-b border-border">
                <th className="px-3 py-2 font-semibold">Ngày</th>
                <th className="px-3 py-2 font-semibold">Đủ dữ liệu</th>
                <th className="px-2 py-2 text-right font-semibold">Min</th>
                <th className="px-2 py-2 text-right font-semibold">Trung bình</th>
                <th className="px-2 py-2 text-right font-semibold">Max</th>
                <th className="px-2 py-2 text-right font-semibold">P95</th>
                <th className="px-3 py-2 text-right font-semibold">{flow ? 'Lít ước tính' : 'Trong ngưỡng'}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border tabular-nums">
              {rows.map((s) => {
                const tone = completenessTone(s.completeness);
                return (
                  <tr key={`${s.day}/${s.zone_id}`}>
                    <td className="whitespace-nowrap px-3 py-2 text-ink">
                      {formatDay(s.day)}
                      {s.is_partial && (
                        <div className="text-[11px] text-ink-subtle">số tạm, tính lúc {formatTime(s.computed_at)}</div>
                      )}
                    </td>
                    <td className="min-w-[13rem] px-3 py-2">
                      <div className="flex items-center gap-2">
                        <div className={`h-2 flex-1 rounded-full ${tone.track}`} role="meter" aria-label={tone.label}
                          aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round((s.completeness ?? 0) * 100)}>
                          <div className={`h-2 rounded-full ${tone.fill}`}
                            style={{ width: `${Math.min(100, (s.completeness ?? 0) * 100)}%` }} />
                        </div>
                        <span className="w-14 text-right font-semibold text-ink">{pct(s.completeness)}</span>
                      </div>
                      <div className="mt-0.5 text-[11px] text-ink-subtle">
                        {s.count.toLocaleString('vi-VN')} / {s.expected_count.toLocaleString('vi-VN')} bản
                      </div>
                    </td>
                    <td className="px-2 py-2 text-right text-ink">{formatValue(sensorType, s.min)}</td>
                    <td className="px-2 py-2 text-right text-ink">{formatValue(sensorType, s.avg)}</td>
                    <td className="px-2 py-2 text-right text-ink">{formatValue(sensorType, s.max)}</td>
                    <td className="px-2 py-2 text-right text-ink">{formatValue(sensorType, s.p95)}</td>
                    <td className="px-3 py-2 text-right text-ink">{flow ? number(observedLitres(s, data.period_s)) : pct(s.pct_in_range)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {data && (
        <p className="mt-2 text-[11px] text-ink-subtle">
          Đơn vị {data.unit}. Ngày tính theo giờ {data.timezone}.
          Đủ dữ liệu = số bản nhận được / số bản kỳ vọng với chu kỳ {data.period_s} s; khoảng thiếu có thể làm sai lệch thống kê.
          {error ? ` Lần tải gần nhất lỗi: ${errorMessage(error)}` : ''}
        </p>
      )}
    </div>
  );
};

export default DailyStatsPanel;
