// src/pages/Home/Home.jsx
// Trang Tổng quan toàn hệ thống (D6): tóm tắt sức khỏe các khu vực nhà kính, pipeline, cảnh báo mở; bấm từng zone đi tới /zones/:gh/:zone.
import React, { useCallback, useMemo } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Activity, AlertTriangle, BellRing, CheckCircle, Clock, Gauge, LayoutGrid, RefreshCw, ShieldAlert, Wifi, WifiOff } from 'lucide-react';
import PresentationButton from '../../components/PresentationButton';
import FieldOverview from '../Zones/FieldOverview';
import TankLevel from '../Zones/TankLevel';
import { tankOf } from '../../utils/irrigation';
import PageHeader from '../../components/PageHeader';
import Button from '../../components/ui/Button';
import { StatCard } from '../../components/ui/Card';
import DataTable from '../../components/ui/DataTable';
import { EmptyState, ErrorState, StaleBanner } from '../../components/ui/StateBlocks';
import StatusBadge from '../../components/ui/StatusBadge';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getActiveAlerts, getCatalog, getPipelineMetrics, getZoneLatest, getZones } from '../../utils/bigdataService';
import { formatGreenhouseHeading, resolveConnectionStatus } from '../../utils/greenhouseService';
import ZoneCard from '../Zones/ZoneCard';
import { formatAlertMessage, formatRuleLabel, statusStyle, timeFormatter } from '../Zones/zoneFormat';

const REFRESH_MS = 15000;

async function fetchSystemOverview(signal) {
  const [catalog, zonesResponse, pipeline] = await Promise.all([
    getCatalog(signal),
    getZones(signal),
    getPipelineMetrics(signal).catch(() => null),
  ]);
  const greenhouses = zonesResponse?.greenhouses || [];
  const entries = greenhouses.flatMap((g) => g.zones.map((z) => [g.greenhouse_id, z.zone_id]));

  const [latestResults, alertResults] = await Promise.all([
    Promise.allSettled(entries.map(([gh, zone]) => getZoneLatest(gh, zone, signal))),
    Promise.allSettled(
      greenhouses.map((g) =>
        getActiveAlerts(g.greenhouse_id, signal).then((page) => ({
          gh: g.greenhouse_id,
          alerts: page.alerts || [],
        }))
      )
    ),
  ]);

  const latest = {};
  let failedZones = 0;
  latestResults.forEach((result, i) => {
    const key = entries[i].join('/');
    if (result.status === 'fulfilled') latest[key] = result.value;
    else failedZones += 1;
  });

  const alerts = alertResults
    .filter((r) => r.status === 'fulfilled')
    .flatMap((r) => r.value.alerts.map((a) => ({ ...a, greenhouse_id: a.greenhouse_id || r.value.gh })))
    .sort((a, b) => (a.started_at < b.started_at ? 1 : -1));

  const failedAlerts = alertResults.filter(r => r.status === 'rejected').length;
  return { catalog, greenhouses, latest, failedZones, alerts, failedAlerts, pipeline };
}

function overviewStatus(data, error, summary, criticalAlerts) {
  const pending = { icon: Clock, cls: 'border-border bg-surface text-ink-muted' };
  const warning = { icon: AlertTriangle, cls: 'border-status-warning-border bg-status-warning-bg text-status-warning-text' };
  const critical = { icon: ShieldAlert, cls: 'border-status-critical-border bg-status-critical-bg text-status-critical-text' };
  if (error && !data) return { ...critical, icon: WifiOff, label: 'Không thể tải tổng quan hệ thống', detail: errorMessage(error) };
  if (!data) return { ...pending, label: 'Đang tải tổng quan', detail: 'Đang kiểm tra tín hiệu và cảnh báo.' };
  if (summary.totalZones > 0 && summary.onlineZones === 0)
    return { ...warning, label: 'Toàn bộ zone đang mất tín hiệu mới', detail: 'Dữ liệu bên dưới là bản lưu gần nhất.' };
  if (criticalAlerts) return { ...critical, label: `${criticalAlerts} cảnh báo nguy hiểm đang mở`, detail: 'Kiểm tra chi tiết trong danh sách bên dưới.' };
  if (data.alerts.length) return { ...warning, label: `Có ${data.alerts.length} cảnh báo cần theo dõi`, detail: 'Bấm vào từng zone để xem cảm biến và điều khiển bơm.' };
  if (error || data.failedAlerts || data.failedZones || summary.staleZones)
    return { ...warning, label: 'Chưa đủ dữ liệu để đánh giá hệ thống', detail: 'Kiểm tra kết nối và thời gian cập nhật của từng nhà kính.' };
  if (!summary.totalZones) return { ...pending, label: 'Chưa có dữ liệu nhà kính', detail: 'Kiểm tra pipeline hoặc simulator đang chạy.' };
  return { label: 'Các zone có tín hiệu', detail: 'Chưa ghi nhận cảnh báo đang mở bắt đầu trong 7 ngày qua.', icon: CheckCircle, cls: 'border-status-ok-border bg-status-ok-bg text-status-ok-text' };
}

const Home = () => {
  const navigate = useNavigate();
  const fetcher = useCallback((signal) => fetchSystemOverview(signal), []);
  const { data, error, loading, lastUpdated, refresh } = usePolling(fetcher, REFRESH_MS, []);

  const greenhouses = useMemo(() => data?.greenhouses || [], [data?.greenhouses]);
  const alerts = useMemo(() => data?.alerts || [], [data?.alerts]);
  const sensors = useMemo(
    () => Object.fromEntries((data?.catalog?.sensors || []).map((s) => [s.sensor_type, s])),
    [data?.catalog]
  );
  const timeZone = data?.catalog?.topology?.timezone || 'Asia/Ho_Chi_Minh';
  const formatTime = useMemo(() => timeFormatter(timeZone, true), [timeZone]);

  const summary = useMemo(() => {
    let totalZones = 0;
    let onlineZones = 0;
    let staleZones = 0;
    let waitingZones = 0;
    let pausedZones = 0;
    const alertCounts = {};

    for (const g of greenhouses) {
      for (const z of g.zones) {
        totalZones += 1;
        const conn = resolveConnectionStatus(z);
        if (conn === 'online') onlineZones += 1;
        else if (conn === 'waiting') waitingZones += 1;
        else if (conn === 'paused') pausedZones += 1;
        else staleZones += 1;
      }
    }
    for (const a of alerts) {
      const key = a.zone_id ? `${a.greenhouse_id}/${a.zone_id}` : a.greenhouse_id;
      alertCounts[key] = alertCounts[key] || { total: 0, critical: 0 };
      alertCounts[key].total += 1;
      if (a.severity === 'critical') alertCounts[key].critical += 1;
    }

    return { totalZones, onlineZones, staleZones, waitingZones, pausedZones, alertCounts };
  }, [greenhouses, alerts]);

  const criticalAlerts = alerts.filter((a) => a.severity === 'critical').length;
  const pipeline = data?.pipeline;
  const pipelineLabel = !pipeline || pipeline.status === 'unavailable'
    ? 'Chưa có'
    : pipeline.status === 'stale'
      ? 'Số liệu cũ'
      : 'Đang chạy';
  const pipelineTone = !pipeline || pipeline.status === 'unavailable'
    ? 'text-ink-subtle'
    : pipeline.status === 'stale'
      ? 'text-status-warning-text'
      : 'text-status-ok-text';

  const statusBanner = overviewStatus(data, error, summary, criticalAlerts);
  const BannerIcon = statusBanner.icon;

  const alertColumns = [
    {
      key: 'started_at',
      header: 'Bắt đầu',
      render: (a) => <span className="text-xs text-ink-muted tabular-nums">{a.started_at ? formatTime(a.started_at) : '—'}</span>,
    },
    {
      key: 'zone',
      header: 'Vị trí',
      render: (a) => a.zone_id ? (
        <Link to={`/zones/${a.greenhouse_id}/${a.zone_id}`} className="font-semibold text-accent-700 hover:underline">
          {a.greenhouse_id} / {a.zone_id}
        </Link>
      ) : (
        <span className="text-ink">{a.greenhouse_id} (nhà kính)</span>
      ),
    },
    {
      key: 'rule',
      header: 'Luật',
      render: (a) => <span className="font-semibold text-ink">{formatRuleLabel(a.rule || a.alert_type)}</span>,
    },
    {
      key: 'severity',
      header: 'Mức',
      render: (a) => <StatusBadge status={a.severity} />,
    },
    {
      key: 'message',
      header: 'Nội dung',
      render: (a) => <span className="text-ink-muted">{formatAlertMessage(a, sensors) || statusStyle(a.severity).label}</span>,
    },
  ];

  return (
    <div className="space-y-6" data-dashboard>
      <PageHeader
        title="Tổng quan hệ thống"
        description={
          data
            ? `Theo dõi nhanh toàn bộ ${summary.totalZones} khu vực nhà kính, mực nước bồn chứa và cảnh báo đang mở.`
            : 'Theo dõi nhanh toàn bộ khu vực nhà kính, mực nước bồn chứa và cảnh báo đang mở.'
        }
        meta={(
          <>
            {error ? <WifiOff size={15} aria-hidden="true" /> : <Wifi size={15} aria-hidden="true" />}
            <span>Cập nhật mỗi {REFRESH_MS / 1000} giây</span>
            {lastUpdated && <span>· lần cuối {lastUpdated.toLocaleString('vi-VN')}</span>}
          </>
        )}
        actions={(
          <>
            <PresentationButton />
            <Link
              to="/bigdata"
              className="inline-flex items-center gap-2 rounded-lg border border-border-control bg-surface px-3.5 py-2 text-sm font-semibold text-ink hover:bg-surface-muted"
            >
              <LayoutGrid size={15} aria-hidden="true" />
              <span>Bảng điều phối Big Data</span>
            </Link>
            <Button type="button" onClick={refresh} disabled={loading}>
              <RefreshCw size={15} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
              <span>{loading && !data ? 'Đang tải' : 'Làm mới'}</span>
            </Button>
          </>
        )}
      />

      {error && data && <ErrorState message={`Lần cập nhật gần nhất lỗi: ${errorMessage(error)}`} onRetry={refresh} />}
      {data?.failedZones > 0 && (
        <StaleBanner message={`${data.failedZones} zone chưa lấy được số đo mới nhất ở lượt này.`} />
      )}
      {data?.failedAlerts > 0 && (
        <StaleBanner message={`Thiếu cảnh báo từ ${data.failedAlerts} nhà kính ở lượt cập nhật này.`} />
      )}

      <div role="status" className={`flex items-start gap-3 rounded-xl border p-4 ${statusBanner.cls}`}>
        <BannerIcon size={20} className="mt-0.5 shrink-0" aria-hidden="true" />
        <div>
          <p className="font-semibold">{statusBanner.label}</p>
          <p className="mt-0.5 text-sm">{statusBanner.detail}</p>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard
          label="Zone trực tuyến"
          value={data ? `${summary.onlineZones}/${summary.totalZones}` : '—'}
          sub={
            [
              summary.staleZones > 0 ? `${summary.staleZones} mất tín hiệu` : null,
              summary.waitingZones > 0 ? `${summary.waitingZones} chờ kết nối` : null,
              summary.pausedZones > 0 ? `${summary.pausedZones} tạm ngừng` : null,
            ].filter(Boolean).join(' · ') || 'Đủ tín hiệu'
          }
          icon={Activity}
          toneClass={summary.onlineZones === summary.totalZones && summary.totalZones > 0 ? 'text-status-ok-text' : 'text-status-warning-text'}
        />
        <StatCard
          label="Cảnh báo đang mở"
          value={data && !data.failedAlerts ? alerts.length : '—'}
          sub="Bắt đầu trong 7 ngày qua"
          icon={BellRing}
          toneClass={alerts.length ? 'text-status-warning-text' : 'text-ink'}
        />
        <StatCard
          label="Cảnh báo nguy hiểm"
          value={data && !data.failedAlerts ? criticalAlerts : '—'}
          sub="Mức critical"
          icon={ShieldAlert}
          toneClass={criticalAlerts ? 'text-status-critical-text' : 'text-ink'}
        />
        <StatCard
          label="Pipeline Spark"
          value={pipelineLabel}
          sub={pipeline?.ingest_rate_1m != null ? `${Number(pipeline.ingest_rate_1m).toLocaleString('vi-VN', { maximumFractionDigits: 1 })} bản/s` : 'Chưa có tốc độ vào'}
          icon={Gauge}
          toneClass={pipelineTone}
        />
      </div>

      {data && greenhouses.length > 0 && (
        <FieldOverview greenhouses={greenhouses} latest={data.latest} sensors={sensors}
          offline={!!error} onSelect={(gh, zone) => navigate(`/zones/${gh}/${zone}`)} />
      )}

      {loading && !data ? (
        <div className="flex justify-center py-12" aria-label="Đang tải dữ liệu">
          <div className="h-9 w-9 animate-spin rounded-full border-2 border-border border-t-brand-700" />
        </div>
      ) : data && greenhouses.length === 0 ? (
        <EmptyState title="Chưa có dữ liệu nhà kính" description="Kiểm tra kết nối pipeline hoặc simulator." />
      ) : (
        greenhouses.map((g) => {
          const tank = tankOf(g, data.latest);
          return (
            <section key={g.greenhouse_id} className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="flex items-center gap-2 text-lg font-bold text-ink">
                  <span>{formatGreenhouseHeading(g)}</span>
                  {summary.alertCounts[g.greenhouse_id] && (
                    <StatusBadge
                      status={summary.alertCounts[g.greenhouse_id].critical ? 'critical' : 'warning'}
                      label={`${summary.alertCounts[g.greenhouse_id].total} cảnh báo bồn`}
                    />
                  )}
                </h2>
                <TankLevel reading={tank} offline={!!error} />
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
                {g.zones.map((z) => (
                  <ZoneCard
                    key={z.zone_id}
                    zone={z}
                    latest={data.latest[`${g.greenhouse_id}/${z.zone_id}`]}
                    alerts={summary.alertCounts[`${g.greenhouse_id}/${z.zone_id}`]}
                    selected={false}
                    onSelect={() => navigate(`/zones/${g.greenhouse_id}/${z.zone_id}`)}
                  />
                ))}
              </div>
            </section>
          );
        })
      )}

      <section className="rounded-xl border border-border bg-surface" aria-labelledby="home-alerts-heading">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
          <h2 id="home-alerts-heading" className="flex items-center gap-2 text-base font-bold text-ink">
            <BellRing size={18} className="text-brand-700" aria-hidden="true" />
            <span>Cảnh báo đang mở gần nhất</span>
          </h2>
          <Link to="/alerts" className="text-xs font-semibold text-accent-700 hover:underline">
            Xem toàn bộ cảnh báo
          </Link>
        </div>
        <DataTable
          columns={alertColumns}
          rows={alerts.slice(0, 12)}
          rowKey={(a) => a.alert_id}
          emptyMessage={error || data?.failedAlerts ? 'Chưa cập nhật đủ cảnh báo.' : !data ? 'Đang tải…' : 'Không có cảnh báo đang mở.'}
        />
      </section>
    </div>
  );
};

export default Home;
