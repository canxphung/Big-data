// src/pages/Zones/AlertsPage.jsx
// Trang danh sách cảnh báo toàn hệ thống (Spark Q4 → /bigdata/alerts).
import React, { useCallback, useMemo } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { AlertTriangle, BellRing, RefreshCw, ShieldAlert } from 'lucide-react';
import PageHeader from '../../components/PageHeader';
import Button from '../../components/ui/Button';
import { StatCard } from '../../components/ui/Card';
import { EmptyState, ErrorState } from '../../components/ui/StateBlocks';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getActiveAlerts, getCatalog, getZones } from '../../utils/bigdataService';
import AlertsPanel from './AlertsPanel';

const REFRESH_MS = 15000;

async function fetchAllAlerts(signal) {
  const [catalog, zones] = await Promise.all([getCatalog(signal), getZones(signal)]);
  const greenhouses = zones?.greenhouses || [];
  if (!greenhouses.length) return { catalog, greenhouses, greenhouseIds: [], alerts: [] };
  const pages = await Promise.all(
    greenhouses.map((g) =>
      getActiveAlerts(g.greenhouse_id, signal).then((page) => ({
        gh: g.greenhouse_id,
        alerts: page.alerts || [],
      }))
    )
  );
  const alerts = pages
    .flatMap((p) => p.alerts.map((a) => ({ ...a, greenhouse_id: a.greenhouse_id || p.gh })))
    .sort((a, b) => (a.started_at < b.started_at ? 1 : -1));
  return {
    catalog, greenhouses,
    greenhouseIds: greenhouses.map((g) => g.greenhouse_id),
    alerts,
  };
}

const AlertsPage = () => {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const initialHouse = searchParams.get('gh') || '';
  const initialZone = searchParams.get('zone') || '';
  const fetcher = useCallback((signal) => fetchAllAlerts(signal), []);
  const { data, error, loading, refresh } = usePolling(fetcher, REFRESH_MS, []);

  const sensors = useMemo(
    () => Object.fromEntries((data?.catalog?.sensors || []).map((s) => [s.sensor_type, s])),
    [data?.catalog]
  );
  const timeZone = data?.catalog?.topology?.timezone || 'Asia/Ho_Chi_Minh';
  const activeAlerts = data?.alerts || [];
  const greenhouseIds = data?.greenhouseIds || [];
  const criticalCount = activeAlerts.filter((a) => a.severity === 'critical').length;
  const warningCount = activeAlerts.filter((a) => a.severity === 'warning').length;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Cảnh báo hệ thống"
        description="Cảnh báo đang mở bắt đầu trong 7 ngày qua và lịch sử sự cố 24 giờ qua."
        actions={(
          <Button type="button" variant="secondary" onClick={refresh} disabled={loading}>
            <RefreshCw size={15} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
            <span>Làm mới</span>
          </Button>
        )}
      />

      {error && !data && <ErrorState message={errorMessage(error)} onRetry={refresh} />}

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <StatCard label="Tổng đang mở" value={data ? activeAlerts.length : '—'} icon={BellRing} />
        <StatCard
          label="Mức nguy hiểm"
          value={data ? criticalCount : '—'}
          icon={ShieldAlert}
          toneClass={criticalCount ? 'text-status-critical-text' : 'text-ink'}
        />
        <StatCard
          label="Mức cảnh báo"
          value={data ? warningCount : '—'}
          icon={AlertTriangle}
          toneClass={warningCount ? 'text-status-warning-text' : 'text-ink'}
        />
      </div>

      {!data && loading ? <p role="status">Đang tải cảnh báo…</p> : !data ? null : greenhouseIds.length === 0 ? (
        <EmptyState title="Chưa có nhà kính hoạt động" description="Chưa ghi nhận topology từ pipeline." />
      ) : (
        <AlertsPanel
          key={`${initialHouse}/${initialZone}`}
          greenhouses={data.greenhouses}
          activeAlerts={activeAlerts}
          activeError={error}
          greenhouseIds={greenhouseIds}
          initialHouse={initialHouse}
          initialZone={initialZone}
          sensors={sensors}
          timeZone={timeZone}
          onSelectZone={(gh, zone) => {
            if (gh && zone) navigate(`/zones/${gh}/${zone}`);
          }}
        />
      )}
    </div>
  );
};

export default AlertsPage;
