// src/pages/Zones/AlertsPanel.jsx
// Bảng cảnh báo (Spark Q4 → /bigdata/alerts). Tab "Đang mở": danh sách trang chính đã tải (status=active, 7 ngày).
// Tab "Gần đây": mọi cảnh báo bắt đầu trong 24 giờ qua của các nhà kính, tải thêm theo cursor của từng nhà kính.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, BellRing, RefreshCw } from 'lucide-react';
import { Select } from '../../components/ui/Field';
import IconButton from '../../components/ui/IconButton';
import StatusBadge from '../../components/ui/StatusBadge';
import Tabs from '../../components/ui/Tabs';
import { errorMessage, getAlerts } from '../../utils/bigdataService';
import { RULE_LABEL, formatAlertNumber, formatRuleLabel, timeFormatter } from './zoneFormat';

const PAGE = 50;
const byStartDesc = (a, b) => (a.started_at < b.started_at ? 1 : a.started_at > b.started_at ? -1 : 0);

const AlertsPanel = ({ activeAlerts, activeError, greenhouseIds, greenhouses = [], fixedZone, initialHouse = '', initialZone = '', sensors, timeZone, onSelectZone }) => {
  const [tab, setTab] = useState('active');
  const [severity, setSeverity] = useState('');
  const [house, setHouse] = useState(initialHouse);
  const [zone, setZone] = useState(initialZone);
  const [rule, setRule] = useState('');
  const request = useRef(null);
  const selectedHouse = greenhouseIds.includes(house) ? house : '';
  const targets = selectedHouse ? [selectedHouse] : greenhouseIds;
  const zoneIds = [...new Set(greenhouses.filter(g => targets.includes(g.greenhouse_id))
    .flatMap(g => g.zones.map(z => z.zone_id)))];
  const selectedZone = zoneIds.includes(zone) ? zone : '';
  // window: khoảng thời gian của lần tải đầu; "Tải thêm" phải gửi đúng khoảng đó, vì cursor gắn với tham số truy vấn.
  const [recent, setRecent] = useState({ items: [], cursors: {}, window: null, loading: false, error: null });
  const formatTime = useMemo(() => timeFormatter(timeZone, true), [timeZone]);
  const ghKey = targets.join(',');

  const loadRecent = useCallback(async (more = false) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setRecent(r => ({ ...r, items: more ? r.items : [], cursors: more ? r.cursors : {}, loading: true, error: null }));
    const to = more && recent.window ? recent.window.to : new Date();
    const from = more && recent.window ? recent.window.from : new Date(to.getTime() - 24 * 3600e3);
    try {
      const targets = more ? Object.entries(recent.cursors).filter(([, c]) => c) : ghKey.split(',').filter(Boolean).map((gh) => [gh, null]);
      const pages = await Promise.all(targets.map(([gh, cursor]) =>
        getAlerts({ gh, status: 'all', signal: controller.signal, rule: rule || undefined, severity: severity || undefined, from, to, limit: PAGE, cursor })
          .then((page) => ({ gh, page }))));
      if (controller.signal.aborted) return;
      setRecent((r) => {
        const items = (more ? r.items : []).concat(
          pages.flatMap(({ gh, page }) => page.alerts.map((a) => ({ ...a, greenhouse_id: gh }))));
        const cursors = more ? { ...r.cursors } : {};
        pages.forEach(({ gh, page }) => { cursors[gh] = page.next_cursor; });
        return { items: items.sort(byStartDesc), cursors, window: { from, to }, loading: false, error: null };
      });
    } catch (err) {
      if (controller.signal.aborted) return;
      setRecent((r) => ({ ...r, loading: false, error: errorMessage(err) }));
    }
  }, [ghKey, severity, rule, recent.cursors, recent.window]);

  useEffect(() => {
    if (tab === 'recent' && ghKey) loadRecent(false);
    return () => request.current?.abort();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, severity, rule, ghKey]);

  const rows = (tab === 'active' ? activeAlerts || [] : recent.items)
    .filter(a => targets.includes(a.greenhouse_id) && (!severity || a.severity === severity)
      && (!rule || rule === a.rule) && (!selectedZone || a.zone_id === selectedZone)
      && (!fixedZone || !a.zone_id || a.zone_id === fixedZone));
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
          {tab === 'recent' && (
            <IconButton label="Tải lại cảnh báo" onClick={() => loadRecent(false)}>
              <RefreshCw size={14} className={recent.loading ? 'animate-spin' : ''} aria-hidden="true" />
            </IconButton>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-2 border-b border-border px-4 py-3 sm:grid-cols-2 lg:grid-cols-4">
        {greenhouseIds.length > 1 && (
          <Select aria-label="Lọc theo nhà kính" value={selectedHouse} onChange={e => { setHouse(e.target.value); setZone(''); }}>
            <option value="">Mọi nhà kính</option>
            {greenhouseIds.map(id => <option key={id} value={id}>{id}</option>)}
          </Select>
        )}
        {!fixedZone && zoneIds.length > 0 && (
          <Select aria-label="Lọc theo zone" value={selectedZone} onChange={e => setZone(e.target.value)}>
            <option value="">Mọi zone</option>
            {zoneIds.map(id => <option key={id} value={id}>{id}</option>)}
          </Select>
        )}
        <Select aria-label="Lọc theo loại sự cố" value={rule} onChange={e => setRule(e.target.value)}>
          <option value="">Mọi loại sự cố</option>
          {Object.entries(RULE_LABEL).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </Select>
        <Select value={severity} onChange={(e) => setSeverity(e.target.value)} aria-label="Lọc theo mức">
          <option value="">Mọi mức</option>
          <option value="critical">Nguy hiểm</option>
          <option value="warning">Cảnh báo</option>
        </Select>
      </div>

      {error && (
        <div className="flex items-center gap-2 px-4 py-2 text-sm text-status-critical-text"><AlertTriangle size={16} aria-hidden="true" /> {error}</div>
      )}
      {rows.length === 0 ? (
        <p className="px-4 py-6 text-center text-sm text-ink-subtle">
          {tab === 'recent' && recent.loading ? 'Đang tải…' : error ? 'Chưa xác định được trạng thái cảnh báo.'
            : hasMore ? 'Chưa có kết quả phù hợp trong các trang đã tải.' : 'Không có cảnh báo phù hợp.'}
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
