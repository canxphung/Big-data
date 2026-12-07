// src/pages/Zones/AlertsPanel.jsx
// Bảng cảnh báo (Spark Q4 → /bigdata/alerts). Tab "Đang mở": danh sách trang chính đã tải (status=active, 7 ngày).
// Tab "Gần đây": mọi cảnh báo bắt đầu trong 24 giờ qua của các nhà kính, tải thêm theo cursor của từng nhà kính.
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { AlertTriangle, BellRing, RefreshCw } from 'lucide-react';
import { Select } from '../../components/ui/Field';
import IconButton from '../../components/ui/IconButton';
import StatusBadge from '../../components/ui/StatusBadge';
import Tabs from '../../components/ui/Tabs';
import { errorMessage, getAlerts } from '../../utils/bigdataService';
import { formatAlertNumber, formatRuleLabel, timeFormatter } from './zoneFormat';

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
    <section className="rounded-xl border border-border bg-surface">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
        <h2 className="flex items-center gap-2 font-semibold text-ink">
          <BellRing size={18} className="text-brand-700" aria-hidden="true" /> Cảnh báo
        </h2>
        <div className="flex flex-wrap items-center gap-2">
          <Tabs
            ariaLabel="Chế độ xem cảnh báo"
            value={tab}
            onChange={setTab}
            tabs={[
              { value: 'active', label: `Đang mở (${(activeAlerts || []).length})` },
              { value: 'recent', label: '24 giờ qua' },
            ]}
          />
          <Select value={severity} onChange={(e) => setSeverity(e.target.value)} aria-label="Lọc theo mức" className="w-auto py-1 text-xs">
            <option value="">Mọi mức</option>
            <option value="critical">Nguy hiểm</option>
            <option value="warning">Cảnh báo</option>
          </Select>
          {tab === 'recent' && (
            <IconButton label="Tải lại cảnh báo" onClick={() => loadRecent(false)}>
              <RefreshCw size={14} className={recent.loading ? 'animate-spin' : ''} aria-hidden="true" />
            </IconButton>
          )}
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 px-4 py-2 text-sm text-status-critical-text"><AlertTriangle size={16} aria-hidden="true" /> {error}</div>
      )}
      {rows.length === 0 ? (
        <p className="px-4 py-6 text-center text-sm text-ink-subtle">
          {tab === 'active' ? 'Không có cảnh báo nào đang mở.' : recent.loading ? 'Đang tải…' : 'Không có cảnh báo trong 24 giờ qua.'}
        </p>
      ) : (
        <div className="max-h-80 overflow-auto">
          <table className="min-w-full text-sm">
            <thead className="sticky top-0 bg-surface-muted text-left text-xs text-ink-muted">
              <tr>
                <th className="px-4 py-2 font-semibold">Bắt đầu</th>
                <th className="px-2 py-2 font-semibold">Vị trí</th>
                <th className="px-2 py-2 font-semibold">Cảm biến</th>
                <th className="px-2 py-2 font-semibold">Luật</th>
                <th className="px-2 py-2 font-semibold">Mức</th>
                <th className="px-2 py-2 text-right font-semibold">Giá trị / ngưỡng</th>
                <th className="px-4 py-2 font-semibold">Trạng thái</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {rows.map((a) => {
                const def = sensors[a.sensor_type];
                return (
                  <tr key={a.alert_id} title={a.message} className="hover:bg-surface-subtle">
                    <td className="whitespace-nowrap px-4 py-2 text-ink-muted tabular-nums">{formatTime(a.started_at)}</td>
                    <td className="whitespace-nowrap px-2 py-2">
                      {a.zone_id ? (
                        <button type="button" onClick={() => onSelectZone?.(a.greenhouse_id, a.zone_id)}
                          className="font-semibold text-accent-700 hover:underline">{a.greenhouse_id} / {a.zone_id}</button>
                      ) : <span className="text-ink">{a.greenhouse_id} (nhà kính)</span>}
                    </td>
                    <td className="px-2 py-2 text-ink">{def?.label || a.sensor_type}</td>
                    <td className="px-2 py-2 text-ink">{formatRuleLabel(a.rule)}</td>
                    <td className="px-2 py-2">
                      <StatusBadge status={a.severity} />
                    </td>
                    <td className="whitespace-nowrap px-2 py-2 text-right text-ink tabular-nums">
                      {formatAlertNumber(a.value) === null ? '—'
                        : `${formatAlertNumber(a.value)}${formatAlertNumber(a.threshold) !== null ? ` / ${formatAlertNumber(a.threshold)}` : ''} ${def?.unit || ''}`}
                    </td>
                    <td className="whitespace-nowrap px-4 py-2 text-xs">
                      {a.resolved
                        ? <span className="text-ink-subtle">Đã đóng {formatTime(a.resolved_at)}</span>
                        : <span className="font-semibold text-status-critical-text">Đang mở</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {hasMore && (
        <div className="border-t border-border px-4 py-2 text-center">
          <button type="button" disabled={recent.loading} onClick={() => loadRecent(true)}
            className="text-sm font-semibold text-accent-700 hover:underline disabled:opacity-50">Tải thêm</button>
        </div>
      )}
    </section>
  );
};

export default AlertsPanel;
