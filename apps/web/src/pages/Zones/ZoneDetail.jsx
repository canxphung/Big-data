// src/pages/Zones/ZoneDetail.jsx
// Trang chi tiết một zone (/zones/:gh/:zone): 10 cảm biến từ catalog, bơm tưới, lịch sử, so sánh zone, thống kê ngày và cảnh báo.
import React, { useCallback, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ArrowLeft, RefreshCw, Wifi, WifiOff } from 'lucide-react';
import PageHeader from '../../components/PageHeader';
import Button from '../../components/ui/Button';
import { Select } from '../../components/ui/Field';
import { EmptyState, ErrorState, StaleBanner } from '../../components/ui/StateBlocks';
import { useAuth } from '../../contexts/authContextStore';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getActiveAlerts, getCatalog, getZoneLatest, getZones } from '../../utils/bigdataService';
import { resolveConnectionStatus } from '../../utils/greenhouseService';
import AlertsPanel from './AlertsPanel';
import DailyStatsPanel from './DailyStatsPanel';
import HistoryChart from './HistoryChart';
import PipelinePanel from './PipelinePanel';
import PumpControl from './PumpControl';
import FaultDialog from './FaultDialog';
import SensorTile from './SensorTile';
import SoilForecast from './SoilForecast';
import ZoneComparisonChart from './ZoneComparisonChart';
import { timeFormatter } from './zoneFormat';

const REFRESH_MS = 5000;
const ALERTS_REFRESH_MS = 15000;

const ZoneDetail = () => {
  const { gh, zone } = useParams();
  const navigate = useNavigate();
  const { hasRole } = useAuth();
  const canControl = hasRole('admin') || hasRole('manager');
  const [sensorType, setSensorType] = useState('temperature');

  const { data: catalog } = usePolling(getCatalog, 0);
  const { data: zonesResponse } = usePolling(getZones, 60000);
  const fetchLatest = useCallback((signal) => getZoneLatest(gh, zone, signal), [gh, zone]);
  const { data: snapshot, error, loading, lastUpdated, refresh } = usePolling(fetchLatest, REFRESH_MS, [gh, zone]);
  const latest = snapshot?.greenhouse_id === gh && snapshot?.zone_id === zone ? snapshot : null;
  const stale = latest && !Object.values(latest.readings).some(r => r?.scope === 'zone' && !r.is_stale);

  const fetchAlerts = useCallback(async (signal) => {
    const page = await getActiveAlerts(gh, signal);
    return (page.alerts || []).map((a) => ({ ...a, greenhouse_id: a.greenhouse_id || gh }));
  }, [gh]);
  const { data: activeAlerts, error: alertsError } = usePolling(fetchAlerts, ALERTS_REFRESH_MS, [gh]);

  const timeZone = catalog?.topology?.timezone || 'Asia/Ho_Chi_Minh';
  const formatTime = timeFormatter(timeZone);
  const sensors = useMemo(
    () => Object.fromEntries((catalog?.sensors || []).map((s) => [s.sensor_type, s])),
    [catalog]
  );
  const greenhouses = useMemo(() => zonesResponse?.greenhouses || [], [zonesResponse]);
  const zoneMeta = useMemo(() => {
    const house = greenhouses.find((g) => g.greenhouse_id === gh);
    return house?.zones?.find((z) => z.zone_id === zone) || null;
  }, [greenhouses, gh, zone]);
  const connStatus = zoneMeta ? resolveConnectionStatus(zoneMeta) : null;
  const zoneAlerts = useMemo(
    () => (activeAlerts || []).filter((a) => !a.zone_id || a.zone_id === zone),
    [activeAlerts, zone]
  );

  const selectSensor = useCallback((name) => setSensorType(name), []);
  const handleSelectZone = useCallback(
    (nextGh, nextZone) => {
      if (nextGh && nextZone) navigate(`/zones/${nextGh}/${nextZone}`);
    },
    [navigate]
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3 text-sm text-ink-muted">
        <Link to="/" className="inline-flex items-center gap-1.5 font-semibold text-accent-700 hover:underline">
          <ArrowLeft size={15} aria-hidden="true" />
          <span>Tổng quan</span>
        </Link>
        <span aria-hidden="true">/</span>
        <Link to="/bigdata" className="font-semibold text-accent-700 hover:underline">
          Khu vực
        </Link>
        <span aria-hidden="true">/</span>
        <span className="font-semibold text-ink">{gh} / {zone}</span>
      </div>

      <PageHeader
        title={`Chi tiết zone ${gh} / ${zone}${zoneMeta?.name ? ` · ${zoneMeta.name}` : ''}`}
        description={
          zoneMeta?.crop_type
            ? `Loại cây trồng: ${zoneMeta.crop_type}. Số đo tức thời từ Redis (Spark Q5), điều khiển bơm và lịch sử cảm biến.`
            : 'Số đo tức thời từ Redis (Spark Q5), điều khiển bơm và lịch sử cảm biến.'
        }
        meta={(
          <>
            {error ? <WifiOff size={15} aria-hidden="true" /> : <Wifi size={15} aria-hidden="true" />}
            <span>Cập nhật mỗi {REFRESH_MS / 1000} giây</span>
            {lastUpdated && <span>· lần cuối {formatTime(lastUpdated)}</span>}
          </>
        )}
        actions={(
          <>
            <label htmlFor="zone-detail-switch" className="text-xs font-semibold text-ink-muted">
              <span className="mb-1 block">Chuyển zone</span>
              <Select
                id="zone-detail-switch"
                value={gh && zone ? `${gh}/${zone}` : ''}
                onChange={(e) => {
                  const [nextGh, nextZone] = e.target.value.split('/');
                  handleSelectZone(nextGh, nextZone);
                }}
                disabled={!greenhouses.length}
                className="min-w-44"
              >
                {!greenhouses.length && <option value={`${gh}/${zone}`}>{gh} / {zone}</option>}
                {greenhouses.map((g) => (
                  <optgroup key={g.greenhouse_id} label={g.greenhouse_id}>
                    {g.zones.map((z) => (
                      <option key={z.zone_id} value={`${g.greenhouse_id}/${z.zone_id}`}>
                        {g.greenhouse_id} / {z.zone_id}{z.name ? ` — ${z.name}` : ''}{z.paused ? ' (tạm ngừng)' : ''}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </Select>
            </label>
            {canControl && <FaultDialog key={gh + zone} gh={gh} zone={zone} readings={!error && latest?.readings} sensors={sensors} />}
            <Button type="button" variant="secondary" onClick={refresh} disabled={loading}>
              <RefreshCw size={15} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
              <span>Làm mới</span>
            </Button>
          </>
        )}
      />

      {error && <ErrorState message={errorMessage(error)} onRetry={refresh} />}
      {connStatus === 'paused' && (
        <StaleBanner message="Khu vực này đang tạm ngừng hoạt động. Dữ liệu cảm biến và lịch tưới tự động tạm dừng cho tới khi admin mở lại." />
      )}
      {connStatus === 'waiting' && (
        <StaleBanner message="Khu vực đã được khai báo và đang chờ kết nối dữ liệu cảm biến đầu tiên từ thiết bị hoặc simulator." />
      )}
      {connStatus !== 'paused' && connStatus !== 'waiting' && stale && (
        <StaleBanner message="Zone chưa có số đo mới. Các giá trị bên dưới là bản lưu gần nhất." />
      )}

      {loading && !latest ? (
        <div className="flex justify-center py-12" aria-label="Đang tải dữ liệu zone">
          <div className="h-9 w-9 animate-spin rounded-full border-2 border-border border-t-brand-700" />
        </div>
      ) : !latest && !error ? (
        <EmptyState title="Chưa có dữ liệu cho zone này" description="Kiểm tra simulator hoặc Spark Q5 đang chạy." />
      ) : (
        <section className="space-y-4">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
            {Object.keys(sensors).map((name) => (
              <SensorTile
                key={name}
                sensorType={name}
                definition={sensors[name]}
                reading={latest?.readings?.[name]}
                active={sensorType === name}
                onSelect={() => selectSensor(name)}
              />
            ))}
          </div>

          <SoilForecast key={`${gh}/${zone}`} gh={gh} zone={zone} catalog={catalog}
            latest={!error && !stale && connStatus !== 'paused' && connStatus !== 'waiting' ? latest : null} />

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <div className="min-w-0 lg:col-span-2">
              <HistoryChart
                gh={gh}
                zone={zone}
                sensorType={sensorType}
                definition={sensors[sensorType]}
                timeZone={timeZone}
              />
            </div>
            <PumpControl key={gh + zone} readings={!error && !stale && latest?.readings} sensors={sensors}
              alerts={!alertsError && activeAlerts && zoneAlerts} gh={gh} zone={zone} canControl={canControl} timeZone={timeZone} />
          </div>

          <ZoneComparisonChart
            gh={gh}
            sensorType={sensorType}
            definition={sensors[sensorType]}
            timeZone={timeZone}
          />

          <DailyStatsPanel
            key={gh + zone}
            gh={gh}
            zone={zone}
            sensorType={sensorType}
            definition={sensors[sensorType]}
            timeZone={timeZone}
          />

          <AlertsPanel
            fixedZone={zone}
            activeAlerts={zoneAlerts}
            activeError={alertsError}
            greenhouseIds={[gh]}
            sensors={sensors}
            timeZone={timeZone}
            onSelectZone={handleSelectZone}
          />

          <PipelinePanel timeZone={timeZone} />
        </section>
      )}
    </div>
  );
};

export default ZoneDetail;
