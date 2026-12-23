// pages/Schedule/IrrigationHistoryPanel.jsx
// Lịch sử tưới 7 ngày: mỗi dòng là một lần bơm thật do thiết bị xác nhận (lệnh tay, lịch, tự động hay tự tưới cục bộ),
// với số lít đo bằng cảm biến lưu lượng. Lọc theo zone ở phía server.
import React, { useCallback, useState } from 'react';
import { Clock, RefreshCw } from 'lucide-react';
import { Select } from '../../components/ui/Field';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage } from '../../utils/bigdataService';
import schedulingService from '../../utils/schedulingService';
import { runStatusLabel, sourceLabel } from '../../utils/auditLogFormat';
import { formatDateTime, litres } from '../../utils/irrigationAnalyticsFormat';
import { durationText, splitZone, waterText, zoneLabel } from '../../utils/irrigationHistory';

const REFRESH_MS = 30000;
const DAYS = 7;

const IrrigationHistoryPanel = ({ zones, timeZone }) => {
  const [filter, setFilter] = useState('');
  const { greenhouse_id: gh, zone_id: zone } = splitZone(filter);
  const fetcher = useCallback(
    (signal) => schedulingService.getIrrigationHistory({ gh, zone, days: DAYS, limit: 50, signal }),
    [gh, zone]
  );
  const { data, error, loading, refresh } = usePolling(fetcher, REFRESH_MS, [gh, zone]);
  const events = data?.events || [];
  const stats = data?.statistics;
  const quality = data?.dataQuality;

  return (
    <div className="bg-surface shadow-sm border border-border rounded-2xl p-5 sm:p-6">
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h2 className="text-lg sm:text-xl font-semibold text-ink flex items-center gap-2">
          <Clock size={20} className="text-status-ok shrink-0" aria-hidden="true" />
          <span>Lịch sử tưới {DAYS} ngày</span>
        </h2>
        <div className="ml-auto flex items-center gap-2">
          <label htmlFor="history-zone" className="sr-only">Lọc theo khu vực</label>
          <Select id="history-zone" value={filter} onChange={(e) => setFilter(e.target.value)} className="w-auto min-w-40">
            <option value="">Tất cả khu vực</option>
            {zones.map((z) => <option key={z.value} value={z.value}>{z.label}</option>)}
          </Select>
          <button type="button" onClick={refresh} title="Làm mới lịch sử tưới" aria-label="Làm mới lịch sử tưới"
            className="p-1.5 rounded-full hover:bg-surface-muted transition-colors disabled:opacity-50" disabled={loading}>
            <RefreshCw size={16} className={`text-ink-subtle ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
          </button>
        </div>
      </div>

      {stats && stats.run_count > 0 && (
        <p className="mb-3 text-sm text-ink-muted">
          {stats.run_count} lần bơm{stats.run_count >= 50 ? ' gần nhất' : ''}, tổng{' '}
          <strong className="text-ink tabular-nums">{litres(stats.water_liters)}</strong> đo bằng cảm biến lưu lượng
          {stats.runs_without_water > 0 && ` · ${stats.runs_without_water} lần không có số đo`}
          {stats.runs_incomplete_water > 0 && ` · ${stats.runs_incomplete_water} lần chỉ đo được một phần`}
        </p>
      )}
      {quality?.readings_error && (
        <p role="status" className="mb-3 text-xs text-status-warning-text">
          Không đọc được số đo lưu lượng nên chưa có lượng nước: {quality.readings_error}
        </p>
      )}
      {error && <p role="alert" className="mb-3 text-sm text-status-critical-text">Lỗi tải lịch sử tưới: {errorMessage(error)}</p>}

      {loading && !data && <p className="text-ink-subtle text-sm">Đang tải lịch sử...</p>}
      {!loading && !error && events.length === 0 && (
        <p className="text-ink-subtle text-sm italic">Chưa có lần bơm nào trong {DAYS} ngày qua{filter ? ' ở khu vực này' : ''}.</p>
      )}
      {events.length > 0 && (
        <div className="max-h-[360px] overflow-auto">
          <table className="w-full text-left text-sm">
            <thead className="bg-surface-subtle sticky top-0">
              <tr>
                <th className="p-3 font-semibold text-ink-muted">Bắt đầu</th>
                <th className="p-3 font-semibold text-ink-muted">Khu vực</th>
                <th className="p-3 font-semibold text-ink-muted">Nguồn</th>
                <th className="p-3 font-semibold text-ink-muted">Thời lượng</th>
                <th className="p-3 font-semibold text-ink-muted">Lượng nước</th>
                <th className="p-3 font-semibold text-ink-muted">Trạng thái</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {events.map((event) => {
                const water = waterText(event);
                return (
                  <tr key={event.run_id} className="hover:bg-brand-50/50 transition-colors">
                    <td className="p-3 text-ink whitespace-nowrap tabular-nums">{formatDateTime(event.timestamp, timeZone)}</td>
                    <td className="p-3 font-medium text-ink whitespace-nowrap">{zoneLabel(event.greenhouse_id, event.zone_id)}</td>
                    <td className="p-3 text-ink-muted whitespace-nowrap">{sourceLabel(event.source)}</td>
                    <td className="p-3 text-ink-muted whitespace-nowrap">{durationText(event)}</td>
                    <td className="p-3 whitespace-nowrap tabular-nums" title={water.note || undefined}>
                      <span className="font-semibold text-ink">{water.text}</span>
                      {water.note && <span className="block text-xs text-ink-subtle">{water.note}</span>}
                    </td>
                    <td className={`p-3 whitespace-nowrap ${event.status === 'running' ? 'font-semibold text-brand-700' : 'text-ink-muted'}`}>
                      {runStatusLabel(event.status)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};

export default IrrigationHistoryPanel;
