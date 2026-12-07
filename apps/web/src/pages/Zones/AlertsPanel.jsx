// src/pages/Zones/AlertsPanel.jsx
// Bảng cảnh báo (Spark Q4 → /bigdata/alerts). Tab "Đang mở": danh sách trang chính đã tải (status=active, 7 ngày).
// Tab "Gần đây": mọi cảnh báo bắt đầu trong 24 giờ qua của các nhà kính, tải thêm theo cursor của từng nhà kính.
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { AlertTriangle, BellRing, RefreshCw } from 'lucide-react';
import { errorMessage, getAlerts } from '../../utils/bigdataService';
import { formatAlertNumber, formatRuleLabel, statusStyle, timeFormatter } from './zoneFormat';

const PAGE = 50;
const byStartDesc = (a, b) => (a.started_at < b.started_at ? 1 : a.started_at > b.started_at ? -1 : 0);

const AlertsPanel = ({ activeAlerts, activeError, greenhouseIds, sensors, timeZone, onSelectZone }) => {
  const [tab, setTab] = useState('active');
  const [severity, setSeverity] = useState('');
  // window: khoảng thời gian của lần tải đầu; "Tải thêm" phải gửi đúng khoảng đó, vì cursor gắn với tham số truy vấn.
  const [recent, setRecent] = useState({ items: [], cursors: {}, window: null, loading: false, error: null });
  const formatTime = useMemo(() => timeFormatter(timeZone, true), [timeZone]);
  const ghKey = greenhouseIds.join(',');

  const loadRecent = useCallback(async (more = false) => {
    setRecent((r) => ({ ...r, loading: true, error: null }));
    const to = more && recent.window ? recent.window.to : new Date();
    const from = more && recent.window ? recent.window.from : new Date(to.getTime() - 24 * 3600e3);
    try {
      const targets = more ? Object.entries(recent.cursors).filter(([, c]) => c) : greenhouseIds.map((gh) => [gh, null]);
      const pages = await Promise.all(targets.map(([gh, cursor]) =>
        getAlerts({ gh, status: 'all', severity: severity || undefined, from, to, limit: PAGE, cursor })
          .then((page) => ({ gh, page }))));
      setRecent((r) => {
        const items = (more ? r.items : []).concat(
          pages.flatMap(({ gh, page }) => page.alerts.map((a) => ({ ...a, greenhouse_id: gh }))));
        const cursors = more ? { ...r.cursors } : {};
        pages.forEach(({ gh, page }) => { cursors[gh] = page.next_cursor; });
        return { items: items.sort(byStartDesc), cursors, window: { from, to }, loading: false, error: null };
      });
    } catch (err) {
      setRecent((r) => ({ ...r, loading: false, error: errorMessage(err) }));
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ghKey, severity, recent.cursors, recent.window]);

  useEffect(() => {
    if (tab === 'recent' && greenhouseIds.length) loadRecent(false);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, severity, ghKey]);

  const rows = (tab === 'active' ? activeAlerts || [] : recent.items)
    .filter((a) => !severity || a.severity === severity);
  const hasMore = tab === 'recent' && Object.values(recent.cursors).some(Boolean);
  const error = tab === 'active' ? (activeError ? errorMessage(activeError) : null) : recent.error;

  return (
    <section className="rounded-xl border border-gray-200 bg-white">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-100 px-4 py-3">
        <h2 className="flex items-center gap-2 font-semibold text-gray-700">
          <BellRing size={18} className="text-indigo-500" /> Cảnh báo
        </h2>
        <div className="flex flex-wrap items-center gap-2">
          <div role="tablist" aria-label="Chế độ xem cảnh báo" className="flex rounded-lg border border-gray-300 p-0.5 text-xs">
            {[['active', `Đang mở (${(activeAlerts || []).length})`], ['recent', '24 giờ qua']].map(([key, text]) => (
              <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => setTab(key)}
                className={`whitespace-nowrap rounded-md px-2.5 py-1 ${tab === key ? 'bg-indigo-600 text-white' : 'text-gray-600 hover:bg-gray-50'}`}>
                {text}
              </button>
            ))}
          </div>
          <select value={severity} onChange={(e) => setSeverity(e.target.value)} aria-label="Lọc theo mức"
            className="rounded-md border border-gray-300 px-2 py-1 text-xs text-gray-700">
            <option value="">Mọi mức</option>
            <option value="critical">Nguy hiểm</option>
            <option value="warning">Cảnh báo</option>
          </select>
          {tab === 'recent' && (
            <button type="button" onClick={() => loadRecent(false)} title="Tải lại" aria-label="Tải lại cảnh báo"
              className="rounded-md p-1.5 text-gray-500 hover:bg-gray-100">
              <RefreshCw size={14} className={recent.loading ? 'animate-spin' : ''} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 px-4 py-2 text-sm text-red-600"><AlertTriangle size={16} /> {error}</div>
      )}
      {rows.length === 0 ? (
        <p className="px-4 py-6 text-center text-sm text-gray-400">
          {tab === 'active' ? 'Không có cảnh báo nào đang mở.' : recent.loading ? 'Đang tải…' : 'Không có cảnh báo trong 24 giờ qua.'}
        </p>
      ) : (
        <div className="max-h-80 overflow-auto">
          <table className="min-w-full text-sm">
            <thead className="sticky top-0 bg-gray-50 text-left text-xs text-gray-500">
              <tr>
                <th className="px-4 py-2 font-medium">Bắt đầu</th>
                <th className="px-2 py-2 font-medium">Vị trí</th>
                <th className="px-2 py-2 font-medium">Cảm biến</th>
                <th className="px-2 py-2 font-medium">Luật</th>
                <th className="px-2 py-2 font-medium">Mức</th>
                <th className="px-2 py-2 font-medium text-right">Giá trị / ngưỡng</th>
                <th className="px-4 py-2 font-medium">Trạng thái</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {rows.map((a) => {
                const def = sensors[a.sensor_type];
                const style = statusStyle(a.severity);
                return (
                  <tr key={a.alert_id} title={a.message} className="hover:bg-gray-50">
                    <td className="whitespace-nowrap px-4 py-2 text-gray-600">{formatTime(a.started_at)}</td>
                    <td className="whitespace-nowrap px-2 py-2">
                      {a.zone_id ? (
                        <button type="button" onClick={() => onSelectZone?.(a.greenhouse_id, a.zone_id)}
                          className="text-indigo-600 hover:underline">{a.greenhouse_id} / {a.zone_id}</button>
                      ) : <span className="text-gray-700">{a.greenhouse_id} (nhà kính)</span>}
                    </td>
                    <td className="px-2 py-2 text-gray-700">{def?.label || a.sensor_type}</td>
                    <td className="px-2 py-2 text-gray-700">{formatRuleLabel(a.rule)}</td>
                    <td className="px-2 py-2">
                      <span className={`inline-block whitespace-nowrap rounded-full border px-2 py-0.5 text-xs ${style.chip}`}>{style.label}</span>
                    </td>
                    <td className="whitespace-nowrap px-2 py-2 text-right text-gray-700">
                      {formatAlertNumber(a.value) === null ? '—'
                        : `${formatAlertNumber(a.value)}${formatAlertNumber(a.threshold) !== null ? ` / ${formatAlertNumber(a.threshold)}` : ''} ${def?.unit || ''}`}
                    </td>
                    <td className="whitespace-nowrap px-4 py-2 text-xs">
                      {a.resolved
                        ? <span className="text-gray-500">Đã đóng {formatTime(a.resolved_at)}</span>
                        : <span className="font-medium text-red-600">Đang mở</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {hasMore && (
        <div className="border-t border-gray-100 px-4 py-2 text-center">
          <button type="button" disabled={recent.loading} onClick={() => loadRecent(true)}
            className="text-sm text-indigo-600 hover:underline disabled:opacity-50">Tải thêm</button>
        </div>
      )}
    </section>
  );
};

export default AlertsPanel;
