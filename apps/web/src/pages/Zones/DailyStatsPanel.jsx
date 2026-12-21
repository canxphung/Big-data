// src/pages/Zones/DailyStatsPanel.jsx
// Thống kê theo ngày của một cảm biến trong zone (/bigdata/daily-stats, batch B1). Ngày theo giờ địa phương của nhà
// kính; hôm nay là số tạm, job tính lại mỗi 15 phút. Trên điện thoại (<= 639px) hiển thị 3 cột chính
// (Ngày · Trung bình · Đủ dữ liệu) để không phải kéo ngang; bấm từng dòng để mở thêm Min/Max/P95/số mẫu.
import React, { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { CalendarDays, ChevronDown, ChevronRight } from 'lucide-react';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getDailyStats } from '../../utils/bigdataService';
import { formatValue, timeFormatter } from './zoneFormat';
import DailySummary from '../Reports/DailySummary';
import { Select } from '../../components/ui/Field';
import { EmptyState, ErrorState } from '../../components/ui/StateBlocks';
import { formatShortDate, number, observedLitres } from '../../utils/analytics';

const REFRESH_MS = 5 * 60e3;

const dayFormat = new Intl.DateTimeFormat('vi-VN', { timeZone: 'UTC', weekday: 'short', day: '2-digit', month: '2-digit' });
const formatDay = (iso) => {
  const [y, m, d] = iso.split('-').map(Number);
  return dayFormat.format(new Date(Date.UTC(y, m - 1, d)));
};
const pct = (ratio) => (ratio === null || ratio === undefined ? '—'
  : `${(ratio * 100).toLocaleString('vi-VN', { maximumFractionDigits: 1 })}%`);

function completenessTone(ratio) {
  if (ratio === null || ratio === undefined) return { fill: 'bg-status-stale', track: 'bg-surface-muted', label: 'Chưa có' };
  if (ratio >= 0.95) return { fill: 'bg-status-ok', track: 'bg-status-ok-bg', label: 'Đủ' };
  if (ratio >= 0.7) return { fill: 'bg-status-warning', track: 'bg-status-warning-bg', label: 'Thiếu một phần' };
  return { fill: 'bg-status-critical', track: 'bg-status-critical-bg', label: 'Thiếu nhiều' };
}

const DailyStatsPanel = ({
  gh,
  zone,
  sensorType,
  definition,
  timeZone,
  range,
  onRange,
  revision = 0,
  showRangeSelect = true,
  showActions = true,
  showSummaryHeader = false,
  includePrint = true,
  collapsibleDetails = false,
  onDataChange = null,
}) => {
  const [localDays, setLocalDays] = useState(7);
  const [expandedDay, setExpandedDay] = useState('');
  const days = range ?? localDays;
  const flow = sensorType === 'water_flow';
  const greenhouseScope = definition?.scope === 'greenhouse';
  const fetcher = useCallback((signal) => getDailyStats({
    gh,
    zone: greenhouseScope ? undefined : zone,
    sensorType,
    days,
    signal,
  }), [gh, zone, greenhouseScope, sensorType, days]);
  const { data, error, loading, refresh } = usePolling(fetcher, REFRESH_MS, [gh, zone, greenhouseScope, sensorType, days, revision]);
  const formatTime = useMemo(() => timeFormatter(timeZone, true), [timeZone]);
  const rows = data?.stats || [];
  const label = definition?.label || sensorType;

  useEffect(() => {
    if (typeof onDataChange === 'function') {
      onDataChange(data || null);
    }
  }, [data, onDataChange]);

  const tableContent = (
    <>
      {/* Bảng gọn cho màn hình điện thoại: Ngày · Trung bình · Đủ dữ liệu, bấm để mở thêm */}
      <div className="sm:hidden">
        <table className="w-full table-fixed text-xs tabular-nums">
          <thead className="bg-surface-muted text-left text-ink-muted">
            <tr className="border-b border-border">
              <th className="w-[38%] px-2 py-2 font-semibold">Ngày</th>
              <th className="w-[32%] px-2 py-2 text-right font-semibold">Trung bình</th>
              <th className="w-[30%] px-2 py-2 text-right font-semibold">Đủ dữ liệu</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((s) => {
              const key = `${s.day}/${s.zone_id}`;
              const isOpen = expandedDay === key;
              const tone = completenessTone(s.completeness);
              return (
                <Fragment key={key}>
                  <tr>
                    <td className="px-2 py-2.5 align-top text-ink">
                      <button
                        type="button"
                        onClick={() => setExpandedDay(isOpen ? '' : key)}
                        aria-expanded={isOpen}
                        className="inline-flex items-center gap-1 text-left font-medium text-ink"
                      >
                        {isOpen ? <ChevronDown size={13} className="shrink-0 text-brand-700" aria-hidden="true" /> : <ChevronRight size={13} className="shrink-0 text-ink-subtle" aria-hidden="true" />}
                        <span>{formatDay(s.day)}</span>
                      </button>
                      {s.is_partial && (
                        <div className="pl-4 text-[10px] text-ink-subtle">tạm {formatTime(s.computed_at)}</div>
                      )}
                    </td>
                    <td className="px-2 py-2.5 text-right align-top font-bold text-ink">
                      {s.count > 0 ? `${formatValue(sensorType, s.avg)} ${data.unit}` : '—'}
                    </td>
                    <td className="px-2 py-2.5 text-right align-top">
                      <span className="font-semibold text-ink">{pct(s.completeness)}</span>
                      <div className={`mt-1 h-1.5 w-full rounded-full ${tone.track}`} aria-hidden="true">
                        <div className={`h-1.5 rounded-full ${tone.fill}`} style={{ width: `${Math.min(100, (s.completeness ?? 0) * 100)}%` }} />
                      </div>
                    </td>
                  </tr>
                  {isOpen && (
                    <tr className="bg-surface-subtle">
                      <td colSpan={3} className="px-3 py-2.5 text-[11px] text-ink-muted">
                        <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
                          <div className="flex justify-between gap-2"><dt>Min</dt><dd className="font-semibold text-ink">{formatValue(sensorType, s.min)} {data.unit}</dd></div>
                          <div className="flex justify-between gap-2"><dt>Max</dt><dd className="font-semibold text-ink">{formatValue(sensorType, s.max)} {data.unit}</dd></div>
                          <div className="flex justify-between gap-2"><dt>P95</dt><dd className="font-semibold text-ink">{formatValue(sensorType, s.p95)} {data.unit}</dd></div>
                          <div className="flex justify-between gap-2">
                            <dt>{flow ? 'Lít ước tính' : 'Trong ngưỡng'}</dt>
                            <dd className="font-semibold text-ink">
                              {flow ? `${number(observedLitres(s, data.period_s))} L` : pct(s.pct_in_range)}
                            </dd>
                          </div>
                          <div className="col-span-2 flex justify-between gap-2">
                            <dt>Số mẫu</dt>
                            <dd className="font-semibold text-ink">
                              {s.count.toLocaleString('vi-VN')} / {s.expected_count.toLocaleString('vi-VN')} bản
                            </dd>
                          </div>
                        </dl>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Bảng đầy đủ cho tablet/desktop */}
      <div className="hidden max-h-96 overflow-auto sm:block">
        <table className="min-w-full text-sm">
          <thead className="sticky top-0 bg-surface-muted text-left text-xs text-ink-muted">
            <tr className="border-b border-border">
              <th className="px-3 py-2 font-semibold">Ngày</th>
              <th className="px-2 py-2 text-right font-semibold">Trung bình</th>
              <th className="px-3 py-2 font-semibold">Đủ dữ liệu</th>
              <th className="px-2 py-2 text-right font-semibold">Min</th>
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
                  <td className="px-2 py-2 text-right font-semibold text-ink">{s.count > 0 ? formatValue(sensorType, s.avg) : '—'}</td>
                  <td className="min-w-[12rem] px-3 py-2">
                    <div className="flex items-center gap-2">
                      <div
                        className={`h-2 flex-1 rounded-full ${tone.track}`}
                        role="meter"
                        aria-label={tone.label}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={Math.round((s.completeness ?? 0) * 100)}
                      >
                        <div
                          className={`h-2 rounded-full ${tone.fill}`}
                          style={{ width: `${Math.min(100, (s.completeness ?? 0) * 100)}%` }}
                        />
                      </div>
                      <span className="w-14 text-right font-semibold text-ink">{pct(s.completeness)}</span>
                    </div>
                    <div className="mt-0.5 text-[11px] text-ink-subtle">
                      {s.count.toLocaleString('vi-VN')} / {s.expected_count.toLocaleString('vi-VN')} bản
                    </div>
                  </td>
                  <td className="px-2 py-2 text-right text-ink">{s.count > 0 ? formatValue(sensorType, s.min) : '—'}</td>
                  <td className="px-2 py-2 text-right text-ink">{s.count > 0 ? formatValue(sensorType, s.max) : '—'}</td>
                  <td className="px-2 py-2 text-right text-ink">{s.count > 0 ? formatValue(sensorType, s.p95) : '—'}</td>
                  <td className="px-3 py-2 text-right text-ink">{flow ? number(observedLitres(s, data.period_s)) : pct(s.pct_in_range)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );

  return (
    <div className="rounded-xl border border-border bg-surface p-4 sm:p-5">
      {(!showSummaryHeader || showRangeSelect) && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          {!showSummaryHeader ? (
            <h3 className="flex flex-wrap items-center gap-2 font-semibold text-ink">
              <CalendarDays size={18} className="text-brand-700" aria-hidden="true" />
              Thống kê theo ngày: {label}
              <span className="text-xs font-normal text-ink-subtle">
                {greenhouseScope ? `cả nhà kính ${gh}` : `${gh} / ${zone}`}
              </span>
            </h3>
          ) : <div />}
          {showRangeSelect && (
            <div>
              <Select aria-label="Khoảng thống kê" value={days} onChange={e => (onRange || setLocalDays)(Number(e.target.value))}>
                {[7, 30, 90].map(n => <option key={n} value={n}>{n} ngày gần nhất</option>)}
              </Select>
            </div>
          )}
        </div>
      )}

      {rows.length > 0 && (
        <DailySummary
          data={data}
          label={label}
          days={days}
          showActions={showActions}
          showHeader={showSummaryHeader}
          includePrint={includePrint}
        />
      )}

      {error && !data ? (
        <ErrorState message={errorMessage(error)} onRetry={refresh} />
      ) : loading && !data ? (
        <div className="flex justify-center py-6" aria-label="Đang tải thống kê ngày">
          <div className="h-7 w-7 animate-spin rounded-full border-b-2 border-t-2 border-brand-700" />
        </div>
      ) : rows.length === 0 ? (
        <EmptyState
          title={`Chưa có mẫu trong ${days} ngày gần nhất`}
          description={
            data?.from_day && data?.to_day
              ? `Không có bản thống kê ngày cho ${label} (${greenhouseScope ? `cả nhà kính ${gh}` : `${gh} / ${zone}`}) từ ${formatShortDate(data.from_day)} đến ${formatShortDate(data.to_day)}. Job B1 tính hôm nay mỗi 15 phút.`
              : 'Chưa có thống kê ngày cho cảm biến này. Job B1 tính hôm nay mỗi 15 phút.'
          }
        />
      ) : collapsibleDetails ? (
        <details className="mt-2 rounded-lg border border-border bg-surface" open>
          <summary className="flex cursor-pointer items-center justify-between px-4 py-3 text-sm font-semibold text-ink">
            <span>Chi tiết theo ngày</span>
            <span className="text-xs font-normal text-ink-muted">{rows.length} dòng</span>
          </summary>
          <div className="border-t border-border">{tableContent}</div>
        </details>
      ) : (
        tableContent
      )}

      {data && (
        <p className="mt-3 text-[11px] text-ink-subtle">
          Đơn vị {data.unit}. Ngày tính theo giờ {data.timezone}.
          Đủ dữ liệu = số bản nhận được / số bản kỳ vọng với chu kỳ {data.period_s} s; khoảng thiếu có thể làm sai lệch thống kê.
          {error ? ` Lần tải gần nhất lỗi: ${errorMessage(error)}.` : ''}
        </p>
      )}
    </div>
  );
};

export default DailyStatsPanel;
