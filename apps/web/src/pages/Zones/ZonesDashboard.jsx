// src/pages/Zones/ZonesDashboard.jsx
// Trang /bigdata — giám sát các khu vực nhà kính từ pipeline Big Data: lưới zone (Redis, Spark Q5) cập nhật mỗi 5 giây,
// chi tiết zone đang chọn (10 cảm biến, bơm, lịch sử thô/aggregate, so sánh zone), bảng cảnh báo (Spark Q4).
// Danh sách nhà kính & khu vực lấy động từ API (ghép active_zones + registry admin), không ghi cứng.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, RefreshCw, Warehouse } from 'lucide-react';
import PresentationButton from '../../components/PresentationButton';
import FieldOverview from './FieldOverview';
import TankLevel from './TankLevel';
import { tankOf } from '../../utils/irrigation';
import PageHeader from '../../components/PageHeader';
import Button from '../../components/ui/Button';
import { StatCard } from '../../components/ui/Card';
import { EmptyState, ErrorState, StaleBanner } from '../../components/ui/StateBlocks';
import StatusBadge from '../../components/ui/StatusBadge';
import { useAuth } from '../../contexts/authContextStore';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getActiveAlerts, getCatalog, getZoneLatest, getZones } from '../../utils/bigdataService';
import { formatGreenhouseHeading, resolveConnectionStatus } from '../../utils/greenhouseService';
import ZoneCard from './ZoneCard';
import SensorTile from './SensorTile';
import DailyStatsPanel from './DailyStatsPanel';
import PipelinePanel from './PipelinePanel';
import HistoryChart from './HistoryChart';
import PumpControl from './PumpControl';
import AlertsPanel from './AlertsPanel';
import ZoneComparisonChart from './ZoneComparisonChart';
import { timeFormatter } from './zoneFormat';

const REFRESH_MS = 5000; // bằng trigger của Spark Q5
const ALERTS_REFRESH_MS = 15000;

async function fetchOverview(signal) {
  const zonesResponse = await getZones(signal);
  const entries = zonesResponse.greenhouses.flatMap((g) => g.zones.map((z) => [g.greenhouse_id, z.zone_id]));
  const results = await Promise.allSettled(entries.map(([gh, zone]) => getZoneLatest(gh, zone, signal)));
  const latest = {};
  let failed = 0;
  results.forEach((result, i) => {
    const key = entries[i].join('/');
    if (result.status === 'fulfilled') latest[key] = result.value;
    else failed += 1;
  });
  return { zones: zonesResponse, latest, failed };
}

/** Cảnh báo đang mở (bắt đầu trong 7 ngày qua) của mọi nhà kính, mới nhất trước. */
async function fetchActiveAlerts(greenhouseIds, signal) {
  const pages = await Promise.all(greenhouseIds.map((gh) =>
    getActiveAlerts(gh, signal).then((page) => ({ gh, page }))));
  return pages.flatMap(({ gh, page }) => page.alerts.map((a) => ({ ...a, greenhouse_id: gh })))
    .sort((a, b) => (a.started_at < b.started_at ? 1 : -1));
}

const ZonesDashboard = () => {
  const { hasRole, isAdmin } = useAuth();
  const canControl = hasRole('admin') || hasRole('manager');
  const adminUser = isAdmin();
  const { data: catalog } = usePolling(getCatalog, 0);
  const { data, error, loading, lastUpdated, refresh } = usePolling(fetchOverview, REFRESH_MS);
  const [selected, setSelected] = useState(null); // { gh, zone }
  const [sensorType, setSensorType] = useState('temperature');

  const timeZone = catalog?.topology?.timezone || 'Asia/Ho_Chi_Minh';
  const sensors = useMemo(
    () => Object.fromEntries((catalog?.sensors || []).map((s) => [s.sensor_type, s])), [catalog]);
  const greenhouses = useMemo(() => data?.zones?.greenhouses || [], [data]);
  const greenhouseIds = useMemo(() => greenhouses.map((g) => g.greenhouse_id), [greenhouses]);
  const ghKey = greenhouseIds.join(',');
  const fetchAlerts = useCallback(
    (signal) => (greenhouseIds.length ? fetchActiveAlerts(greenhouseIds, signal) : Promise.resolve([])),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [ghKey]);
  const { data: activeAlerts, error: alertsError } = usePolling(fetchAlerts, ALERTS_REFRESH_MS, [ghKey]);
  const alertCounts = useMemo(() => {
    const counts = {};
    for (const a of activeAlerts || []) {
      const key = a.zone_id ? `${a.greenhouse_id}/${a.zone_id}` : a.greenhouse_id;
      counts[key] = counts[key] || { total: 0, critical: 0 };
      counts[key].total += 1;
      if (a.severity === 'critical') counts[key].critical += 1;
    }
    return counts;
  }, [activeAlerts]);
  const detailRef = useRef(null);
  const selectZone = useCallback((gh, zone) => {
    setSelected({ gh, zone });
    detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, []);

  useEffect(() => {
    if (!selected && greenhouses.length && greenhouses[0].zones.length) {
      setSelected({ gh: greenhouses[0].greenhouse_id, zone: greenhouses[0].zones[0].zone_id });
    }
  }, [greenhouses, selected]);

  const summary = useMemo(() => {
    let total = 0; let online = 0; let waiting = 0; let paused = 0; let warning = 0; let critical = 0;
    for (const g of greenhouses) {
      for (const z of g.zones) {
        total += 1;
        const conn = resolveConnectionStatus(z);
        if (conn === 'online') online += 1;
        else if (conn === 'waiting') waiting += 1;
        else if (conn === 'paused') paused += 1;
        if (conn === 'paused') continue;
        for (const reading of Object.values(data.latest[`${g.greenhouse_id}/${z.zone_id}`]?.readings || {})) {
          if (!reading || reading.is_stale || reading.scope === 'greenhouse') continue;
          if (reading.status === 'warning') warning += 1;
          if (reading.status === 'critical') critical += 1;
        }
      }
    }
    return { total, online, waiting, paused, warning, critical };
  }, [greenhouses, data]);

  const selectedZoneMeta = useMemo(() => {
    if (!selected) return null;
    const gh = greenhouses.find((g) => g.greenhouse_id === selected.gh);
    return gh?.zones.find((z) => z.zone_id === selected.zone) || null;
  }, [greenhouses, selected]);

  const selectedLatest = selected ? data?.latest[`${selected.gh}/${selected.zone}`] : null;
  const formatTime = timeFormatter(timeZone);
  const selectSensor = useCallback((name) => setSensorType(name), []);

  return (
    <div className="space-y-6" data-dashboard>
      <PageHeader
        title="Giám sát nhà kính"
        description="Chọn một zone để xem lịch sử và điều khiển bơm."
        meta={`Cập nhật mỗi ${REFRESH_MS / 1000} giây${lastUpdated ? ` · lần cuối ${formatTime(lastUpdated)}` : ''}`}
        actions={(
          <>
          {adminUser && (
            <Link
              to="/greenhouses"
              className="inline-flex items-center gap-1.5 rounded-lg border border-border-control bg-surface px-3.5 py-2 text-sm font-semibold text-ink hover:bg-surface-muted"
            >
              <Warehouse size={15} aria-hidden="true" />
              <span>Quản lý nhà kính</span>
            </Link>
          )}
          <PresentationButton />
          <Button type="button" variant="secondary" onClick={refresh}>
            <RefreshCw size={15} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
            <span>Làm mới</span>
          </Button>
          </>
        )}
      />

      {error && (
        <ErrorState
          message={`${data ? 'Lần cập nhật gần nhất lỗi, đang hiển thị dữ liệu trước đó: ' : 'Không tải được dữ liệu: '}${errorMessage(error)}`}
          onRetry={refresh}
        />
      )}
      {data?.failed > 0 && (
        <StaleBanner message={`${data.failed} zone không tải được giá trị mới nhất ở lượt này.`} />
      )}

      {data && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <StatCard
            label="Zone trực tuyến"
            value={`${summary.online}/${summary.total}`}
            sub={[
              summary.waiting > 0 ? `${summary.waiting} chờ kết nối` : null,
              summary.paused > 0 ? `${summary.paused} tạm ngừng` : null,
            ].filter(Boolean).join(' · ') || undefined}
            toneClass={summary.online === summary.total ? 'text-status-ok-text' : 'text-status-warning-text'}
          />
          <StatCard
            label="Cảnh báo đang mở"
            value={activeAlerts ? activeAlerts.length : '…'}
            toneClass={activeAlerts?.some((a) => a.severity === 'critical') ? 'text-status-critical-text' : activeAlerts?.length ? 'text-status-warning-text' : 'text-ink'}
          />
          <StatCard
            label="Cảm biến cảnh báo"
            value={summary.warning}
            toneClass={summary.warning ? 'text-status-warning-text' : 'text-ink'}
          />
          <StatCard
            label="Cảm biến nguy hiểm"
            value={summary.critical}
            toneClass={summary.critical ? 'text-status-critical-text' : 'text-ink'}
          />
        </div>
      )}

      {data && greenhouses.length > 0 && (
        <FieldOverview greenhouses={greenhouses} latest={data.latest} sensors={sensors}
          offline={!!error} onSelect={selectZone} />
      )}

      {data && greenhouses.length > 0 && (
        <AlertsPanel greenhouses={greenhouses} activeAlerts={activeAlerts} activeError={alertsError} greenhouseIds={greenhouseIds}
          sensors={sensors} timeZone={timeZone} onSelectZone={selectZone} />
      )}

      {loading && !data ? (
        <div className="flex justify-center py-16">
          <div className="h-10 w-10 animate-spin rounded-full border-2 border-border border-t-brand-700" />
        </div>
      ) : data && greenhouses.length === 0 ? (
        <EmptyState
          title="Chưa có zone nào gửi dữ liệu"
          description="Kiểm tra simulator/bridge và Spark (profile pipeline)."
        />
      ) : (
        greenhouses.map((g) => {
          const tank = tankOf(g, data.latest);
          return (
            <section key={g.greenhouse_id}>
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <h2 className="flex items-center gap-2 text-lg font-bold text-ink">
                  <span>{formatGreenhouseHeading(g)}</span>
                  {alertCounts[g.greenhouse_id] && (
                    <StatusBadge
                      status={alertCounts[g.greenhouse_id].critical ? 'critical' : 'warning'}
                      label={`${alertCounts[g.greenhouse_id].total} cảnh báo bồn`}
                    />
                  )}
                </h2>
                <TankLevel reading={tank} offline={!!error} />
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
                {g.zones.map((z) => (
                  <ZoneCard key={z.zone_id} zone={z} latest={data.latest[`${g.greenhouse_id}/${z.zone_id}`]}
                    alerts={alertCounts[`${g.greenhouse_id}/${z.zone_id}`]}
                    selected={selected?.gh === g.greenhouse_id && selected?.zone === z.zone_id}
                    onSelect={() => setSelected({ gh: g.greenhouse_id, zone: z.zone_id })} />
                ))}
              </div>
            </section>
          );
        })
      )}

      {selected && data && (
        <section className="scroll-mt-28 space-y-3" ref={detailRef}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-lg font-bold text-ink">
              Xem nhanh {selected.gh} / {selected.zone}
              {selectedZoneMeta?.name ? ` · ${selectedZoneMeta.name}` : ''}
              <span className="mt-0.5 block text-xs font-normal text-ink-subtle sm:ml-2 sm:mt-0 sm:inline">
                Bấm vào một cảm biến để xem lịch sử
              </span>
            </h2>
            <Link
              to={`/zones/${selected.gh}/${selected.zone}`}
              className="inline-flex items-center gap-1 text-xs font-semibold text-accent-700 hover:underline"
            >
              <span>Mở trang chi tiết zone</span>
              <ArrowRight size={14} aria-hidden="true" />
            </Link>
          </div>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
            {Object.keys(sensors).map((name) => (
              <SensorTile key={name} sensorType={name} definition={sensors[name]}
                reading={selectedLatest?.readings?.[name]} active={sensorType === name}
                onSelect={() => selectSensor(name)} />
            ))}
          </div>
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            <div className="min-w-0 lg:col-span-2">
              <HistoryChart gh={selected.gh} zone={selected.zone} sensorType={sensorType}
                definition={sensors[sensorType]} timeZone={timeZone} />
            </div>
            <PumpControl key={selected.gh + selected.zone} readings={!error && selectedLatest?.readings} sensors={sensors}
              alerts={!alertsError && activeAlerts?.filter(a => a.greenhouse_id === selected.gh && (!a.zone_id || a.zone_id === selected.zone))}
              gh={selected.gh} zone={selected.zone} canControl={canControl} timeZone={timeZone} />
          </div>
          <ZoneComparisonChart gh={selected.gh} sensorType={sensorType} definition={sensors[sensorType]}
            timeZone={timeZone} />
          <DailyStatsPanel key={selected.gh + selected.zone} gh={selected.gh} zone={selected.zone} sensorType={sensorType}
            definition={sensors[sensorType]} timeZone={timeZone} />
        </section>
      )}

      <PipelinePanel timeZone={timeZone} />
    </div>
  );
};

export default ZonesDashboard;
