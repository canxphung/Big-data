import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, useOutletContext } from 'react-router-dom';
import { AlertTriangle, BellRing, Download, Printer, RefreshCw } from 'lucide-react';
import PageHeader from '../../components/PageHeader';
import Graph from '../../components/Graph';
import Button from '../../components/ui/Button';
import { Select } from '../../components/ui/Field';
import { EmptyState, ErrorState } from '../../components/ui/StateBlocks';
import DailyStatsPanel from '../Zones/DailyStatsPanel';
import HouseAnalysis from './HouseAnalysis';
import Correlation from './Correlation';
import { saveCsvBlob, saveDailyCsv } from '../../utils/reportExport';
import { useIndependentSeriesHistory } from '../../hooks/useSensorData';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getCatalog, getZones } from '../../utils/bigdataService';
import {
  buildMinuteTimeline,
  compareZonesCsv,
  formatGapDuration,
  formatInZone,
  live24hCsv,
  number,
} from '../../utils/analytics';
import { CHART_SERIES } from '../../utils/chartTheme';

const CLIMATE_TYPES = ['soil_moisture', 'temperature', 'humidity'];

const VIEW_TABS = [
  { id: 'daily', label: 'Theo ngày' },
  { id: 'compare', label: 'So sánh zone' },
  { id: 'live', label: '24 giờ qua' },
];

const SENSOR_COLORS = {
  soil_moisture: CHART_SERIES.soil,
  temperature: CHART_SERIES.temperature,
  humidity: CHART_SERIES.humidity,
  light: CHART_SERIES.light,
  water_flow: CHART_SERIES.correlation,
  water_level: CHART_SERIES.primary,
};

function sensorDomain(unit) {
  if (unit === '%') return [0, 100];
  if (unit === 'L/phút' || unit === 'L/min' || unit === 'lux' || unit === 'lx') return [0, 'auto'];
  return ['auto', 'auto'];
}

function LivePrintReport({ gh, zone, label, unit, timeZone, stats, points, sensorType, latestTime }) {
  return createPortal(
    <article className="daily-print hidden">
      <h1 className="text-xl font-bold">SmartWater · 24 giờ qua · {label}</h1>
      <p className="my-2 text-sm">
        {gh} / {zone || 'Cả nhà kính'} · Đơn vị {unit} · Múi giờ {timeZone}
        {latestTime ? ` · Bản đo mới nhất: ${formatInZone(latestTime, timeZone)}` : ''}
      </p>
      <p className="mb-3 text-xs">
        {stats.presentCount.toLocaleString('vi-VN')}/{stats.totalMinutes.toLocaleString('vi-VN')} phút có dữ liệu ·
        TB {number(stats.avg)} {unit} · Min {number(stats.min)} {unit} · Max {number(stats.max)} {unit}
      </p>
      <table className="mt-2 w-full text-right text-xs tabular-nums">
        <thead>
          <tr>
            <th className="py-1.5 text-left">Thời điểm ({timeZone})</th>
            <th className="py-1.5">Giá trị ({unit})</th>
          </tr>
        </thead>
        <tbody>
          {points.filter((_, idx) => idx % 15 === 0 || idx === points.length - 1).map((p) => (
            <tr key={p.iso} className="break-inside-avoid border-t border-border">
              <td className="py-1 text-left">{p.label}</td>
              <td>{number(p[sensorType])}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </article>,
    document.body
  );
}

const Reports = () => {
  const outlet = useOutletContext() || {};
  const shellData = outlet.shellData;
  const hasShell = Boolean(shellData);

  // Tái dùng catalog và danh sách zone từ AppShell để tránh gọi trùng trên lần mở trang.
  // Nếu Reports chạy độc lập ngoài AppShell thì tự tải bằng usePolling.
  const fallbackFetcher = useCallback(async (signal) => {
    if (hasShell) return null;
    const [catalog, zones] = await Promise.all([getCatalog(signal), getZones(signal)]);
    return { catalog, zones };
  }, [hasShell]);
  const fallbackTopology = usePolling(fallbackFetcher, 0, [hasShell]);

  const catalog = hasShell ? shellData.data?.catalog : fallbackTopology.data?.catalog;
  const zonesPayload = hasShell ? shellData.data?.zones : fallbackTopology.data?.zones;
  const topologyError = hasShell
    ? (shellData.error ? errorMessage(shellData.error) : null)
    : (fallbackTopology.error ? errorMessage(fallbackTopology.error) : null);
  const topologyLoading = hasShell ? shellData.loading : fallbackTopology.loading;
  const retryTopology = hasShell ? shellData.refresh : fallbackTopology.refresh;

  const greenhouses = useMemo(() => zonesPayload?.greenhouses || [], [zonesPayload]);
  const sensors = useMemo(
    () => Object.fromEntries((catalog?.sensors || []).map((sensor) => [sensor.sensor_type, sensor])),
    [catalog]
  );
  const sensorList = useMemo(() => catalog?.sensors || [], [catalog]);
  const timeZone = catalog?.topology?.timezone || 'Asia/Ho_Chi_Minh';

  const [view, setView] = useState('daily');
  const [selectedGh, setSelectedGh] = useState('');
  const [selectedZone, setSelectedZone] = useState('');
  const [sensorType, setSensorType] = useState('soil_moisture');
  const [days, setDays] = useState(7);
  const [revision, setRevision] = useState(0);
  const [dailyExportData, setDailyExportData] = useState(null);
  const [compareExportData, setCompareExportData] = useState(null);
  const [secondaryOpen, setSecondaryOpen] = useState(false);

  const zoneSelectRef = useRef(null);

  // Giữ lựa chọn hợp lệ khi topology tải xong hoặc đổi nhà kính.
  useEffect(() => {
    if (!greenhouses.length) return;
    const currentHouse = greenhouses.find((item) => item.greenhouse_id === selectedGh)
      || greenhouses.find((item) => item.zones?.length)
      || greenhouses[0];
    if (currentHouse.greenhouse_id !== selectedGh) {
      setSelectedGh(currentHouse.greenhouse_id);
    }
    const houseZones = currentHouse.zones || [];
    if (!houseZones.some((item) => item.zone_id === selectedZone)) {
      setSelectedZone(houseZones[0]?.zone_id || '');
    }
  }, [greenhouses, selectedGh, selectedZone]);

  useEffect(() => {
    if (!sensorList.length) return;
    if (!sensors[sensorType]) {
      setSensorType(sensors.soil_moisture ? 'soil_moisture' : sensorList[0].sensor_type);
    }
  }, [sensorList, sensors, sensorType]);

  const gh = selectedGh;
  const zone = selectedZone;
  const definition = sensors[sensorType];
  const sensorLabel = definition?.label || sensorType;
  const greenhouseScope = definition?.scope === 'greenhouse';
  const currentHouseZones = useMemo(
    () => greenhouses.find((item) => item.greenhouse_id === gh)?.zones || [],
    [greenhouses, gh]
  );

  // Chế độ 24 giờ: chỉ tải chuỗi đang chọn trước, tách rời hoàn toàn lỗi từng cảm biến.
  const primaryTypes = useMemo(() => (sensorType ? [sensorType] : []), [sensorType]);
  const primaryHistory = useIndependentSeriesHistory({
    gh,
    zone: greenhouseScope ? undefined : zone,
    sensorTypes: primaryTypes,
    hours: 24,
    enabled: view === 'live' && Boolean(gh && (greenhouseScope || zone)),
    revision,
  });

  // Các biểu đồ khí hậu còn lại & tương quan chỉ tải khi người dùng mở mục thu gọn.
  const secondaryHistory = useIndependentSeriesHistory({
    gh,
    zone,
    sensorTypes: CLIMATE_TYPES,
    hours: 24,
    enabled: view === 'live' && secondaryOpen && Boolean(gh && zone),
    revision,
  });

  const primarySeriesState = primaryHistory.series[sensorType];
  const primaryTimeline = useMemo(() => {
    if (view !== 'live' || !primaryHistory.windowEnd) return null;
    const map = primarySeriesState?.data ? { [sensorType]: primarySeriesState.data } : {};
    return buildMinuteTimeline(map, {
      sensorTypes: [sensorType],
      hours: 24,
      to: primaryHistory.windowEnd,
      timeZone,
    });
  }, [view, primaryHistory.windowEnd, primarySeriesState?.data, sensorType, timeZone]);

  const primaryStats = primaryTimeline?.stats?.[sensorType] || null;
  const primaryUnit = primarySeriesState?.data?.unit || definition?.unit || '';
  const primaryPanel = useMemo(() => [{
    key: sensorType,
    label: `${sensorLabel}${primaryUnit ? ` (${primaryUnit})` : ''}`,
    unit: primaryUnit,
    color: SENSOR_COLORS[sensorType] || CHART_SERIES.primary,
    domain: sensorDomain(primaryUnit),
  }], [sensorType, sensorLabel, primaryUnit]);

  const longestGap = useMemo(() => {
    const gaps = primaryStats?.gaps || [];
    if (!gaps.length) return null;
    return gaps.reduce((max, item) => (item.minutes > max.minutes ? item : max), gaps[0]);
  }, [primaryStats]);

  const secondaryChartData = useMemo(() => {
    const out = {};
    for (const type of CLIMATE_TYPES) {
      if (secondaryHistory.series[type]?.data) {
        out[type] = secondaryHistory.series[type].data;
      }
    }
    return out;
  }, [secondaryHistory.series]);

  const secondaryErrors = useMemo(() => {
    const out = {};
    for (const type of CLIMATE_TYPES) {
      if (secondaryHistory.series[type]?.error) {
        out[type] = errorMessage(secondaryHistory.series[type].error);
      }
    }
    return out;
  }, [secondaryHistory.series]);

  const handleSelectZoneFromCompare = useCallback((targetGh, targetZone) => {
    setSelectedGh(targetGh);
    setSelectedZone(targetZone);
    setView('daily');
    setTimeout(() => zoneSelectRef.current?.focus(), 0);
  }, []);

  const handleRefresh = useCallback(() => {
    if (!greenhouses.length || topologyError) {
      retryTopology?.();
    }
    if (view === 'live') {
      primaryHistory.refreshAll();
      if (secondaryOpen) secondaryHistory.refreshAll();
    } else {
      setRevision((prev) => prev + 1);
    }
  }, [greenhouses.length, topologyError, retryTopology, view, primaryHistory, secondaryOpen, secondaryHistory]);

  const handleExportCsv = useCallback(() => {
    if (view === 'daily' && dailyExportData) {
      saveDailyCsv(dailyExportData, sensorLabel);
      return;
    }
    if (view === 'compare' && compareExportData?.data) {
      const { data, zoneRows, flow } = compareExportData;
      const content = compareZonesCsv(zoneRows, {
        gh,
        sensorLabel,
        unit: data.unit,
        fromDay: data.from_day,
        toDay: data.to_day,
        flow,
      });
      saveCsvBlob(content, `compare_${gh}_${sensorType}_${data.from_day}_${data.to_day}.csv`);
      return;
    }
    if (view === 'live' && primaryTimeline) {
      const content = live24hCsv(primaryTimeline.points, {
        gh,
        zone: greenhouseScope ? '' : zone,
        sensorType,
        sensorLabel,
        unit: primaryUnit,
        timeZone,
      });
      saveCsvBlob(content, `live24h_${gh}_${greenhouseScope ? 'all' : zone}_${sensorType}.csv`);
    }
  }, [view, dailyExportData, compareExportData, primaryTimeline, gh, zone, greenhouseScope, sensorType, sensorLabel, primaryUnit, timeZone]);

  const canExportCsv = (view === 'daily' && Boolean(dailyExportData?.stats?.length))
    || (view === 'compare' && Boolean(compareExportData?.zoneRows?.length))
    || (view === 'live' && Boolean(primaryTimeline && primaryStats?.presentCount > 0));

  const csvLabel = view === 'daily'
    ? 'Xuất CSV ngày'
    : view === 'compare'
      ? 'Xuất CSV so sánh'
      : 'Xuất CSV 24 giờ';

  const alertsHref = gh
    ? (view === 'compare' || greenhouseScope || !zone
      ? `/alerts?gh=${encodeURIComponent(gh)}`
      : `/alerts?gh=${encodeURIComponent(gh)}&zone=${encodeURIComponent(zone)}`)
    : '/alerts';

  const alertsLabel = gh
    ? (view === 'compare' || greenhouseScope || !zone
      ? `Xem cảnh báo của nhà kính ${gh}`
      : `Xem cảnh báo của ${gh} / ${zone}`)
    : 'Xem tất cả cảnh báo';

  return (
    <div className="space-y-4">
      <PageHeader
        title="Báo cáo"
        description="Theo dõi số liệu ngày, so sánh zone và diễn biến 24 giờ theo giờ nhà kính."
        actions={(
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              size="sm"
              onClick={handleExportCsv}
              disabled={!canExportCsv}
            >
              <Download size={14} aria-hidden="true" />
              <span>{csvLabel}</span>
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => window.print()}
              disabled={!canExportCsv}
            >
              <Printer size={14} aria-hidden="true" />
              <span>In / PDF</span>
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={handleRefresh}
              aria-label="Làm mới báo cáo"
            >
              <RefreshCw size={14} className={topologyLoading || primarySeriesState?.loading ? 'animate-spin' : ''} aria-hidden="true" />
              <span className="hidden sm:inline">Làm mới</span>
            </Button>
          </div>
        )}
      />

      {/* Thanh chọn 3 chế độ báo cáo */}
      <nav aria-label="Chế độ báo cáo" className="flex gap-5 border-b border-border sm:gap-7">
        {VIEW_TABS.map((tab) => {
          const active = view === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              aria-pressed={active}
              onClick={() => setView(tab.id)}
              className={`min-h-[44px] border-b-[3px] px-1 text-sm font-semibold transition-colors ${
                active
                  ? 'border-brand-700 text-brand-700'
                  : 'border-transparent text-ink-muted hover:text-ink'
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </nav>

      {/* Bộ lọc gọn: mobile xếp Zone + Kỳ cạnh nhau, Cảm biến dòng kế */}
      <div
        className={`grid gap-3 ${
          view === 'daily'
            ? 'grid-cols-2 md:grid-cols-[1fr_1.3fr_1fr]'
            : view === 'compare'
              ? 'grid-cols-2 md:grid-cols-[1fr_1.3fr_1fr]'
              : 'grid-cols-2 md:grid-cols-2'
        }`}
      >
        <label htmlFor="reports-zone-select" className="min-w-0 text-xs font-semibold text-ink-muted">
          <span className="mb-1 block">{view === 'compare' ? 'Nhà kính' : 'Nhà kính / Zone'}</span>
          <Select
            ref={zoneSelectRef}
            id="reports-zone-select"
            value={
              view === 'compare'
                ? gh
                : (gh && zone ? `${gh}/${zone}` : '')
            }
            onChange={(event) => {
              if (view === 'compare') {
                setSelectedGh(event.target.value);
              } else {
                const [nextGh, nextZone] = event.target.value.split('/');
                setSelectedGh(nextGh);
                setSelectedZone(nextZone);
              }
            }}
            disabled={!greenhouses.length}
          >
            {!greenhouses.length && (
              <option value="">{topologyError ? 'Lỗi tải danh sách zone' : 'Đang tải zone...'}</option>
            )}
            {view === 'compare'
              ? greenhouses.map((item) => (
                <option key={item.greenhouse_id} value={item.greenhouse_id}>
                  {item.greenhouse_id}
                </option>
              ))
              : greenhouses.map((item) => (
                <optgroup key={item.greenhouse_id} label={item.greenhouse_id}>
                  {(item.zones || []).map((z) => (
                    <option key={z.zone_id} value={`${item.greenhouse_id}/${z.zone_id}`}>
                      {item.greenhouse_id} / {z.zone_id}
                    </option>
                  ))}
                </optgroup>
              ))}
          </Select>
        </label>

        <label
          htmlFor="reports-sensor-select"
          className={`min-w-0 text-xs font-semibold text-ink-muted ${view === 'live' ? '' : 'col-span-2 md:col-span-1 order-3 md:order-none'}`}
        >
          <span className="mb-1 block">Cảm biến</span>
          <Select
            id="reports-sensor-select"
            value={sensorType}
            onChange={(event) => setSensorType(event.target.value)}
            disabled={!sensorList.length}
          >
            {!sensorList.length && <option value={sensorType}>{sensorLabel}</option>}
            {sensorList.map((sensor) => (
              <option key={sensor.sensor_type} value={sensor.sensor_type}>
                {sensor.label}{sensor.scope === 'greenhouse' ? ' (cả nhà kính)' : ''}
              </option>
            ))}
          </Select>
        </label>

        {view !== 'live' && (
          <label htmlFor="reports-days-select" className="min-w-0 text-xs font-semibold text-ink-muted order-2 md:order-none">
            <span className="mb-1 block">Khoảng báo cáo</span>
            <Select
              id="reports-days-select"
              value={days}
              onChange={(event) => setDays(Number(event.target.value))}
            >
              <option value={7}>7 ngày</option>
              <option value={30}>30 ngày</option>
              <option value={90}>90 ngày</option>
            </Select>
          </label>
        )}
      </div>

      {/* Lỗi tải topology / danh sách zone (1 nơi duy nhất, luôn có nút Thử lại hoạt động) */}
      {topologyError && !greenhouses.length && (
        <ErrorState
          message={`Không tải được danh sách zone hoặc danh mục cảm biến: ${topologyError}`}
          onRetry={retryTopology}
        />
      )}

      {!topologyLoading && !topologyError && !greenhouses.length && (
        <EmptyState title="Chưa có nhà kính hoặc zone để tạo báo cáo" />
      )}

      {/* Chế độ 1: Theo ngày */}
      {view === 'daily' && gh && (greenhouseScope || zone) && (
        <DailyStatsPanel
          key={`daily-${gh}-${greenhouseScope ? 'all' : zone}-${sensorType}-${days}`}
          gh={gh}
          zone={zone}
          sensorType={sensorType}
          definition={definition}
          timeZone={timeZone}
          range={days}
          onRange={setDays}
          revision={revision}
          showRangeSelect={false}
          showActions={false}
          showSummaryHeader
          includePrint
          collapsibleDetails
          onDataChange={setDailyExportData}
        />
      )}

      {/* Chế độ 2: So sánh zone */}
      {view === 'compare' && gh && (
        <HouseAnalysis
          key={`compare-${gh}-${sensorType}-${days}`}
          gh={gh}
          zones={currentHouseZones}
          zone={zone}
          sensors={sensors}
          sensorType={sensorType}
          onSelect={handleSelectZoneFromCompare}
          days={days}
          revision={revision}
          onDataChange={setCompareExportData}
          includePrint
        />
      )}

      {/* Chế độ 3: 24 giờ qua */}
      {view === 'live' && gh && (greenhouseScope || zone) && (
        <div className="space-y-4">
          <section className="rounded-xl border border-border bg-surface p-4 sm:p-5" aria-labelledby="live-primary-heading">
            <div className="mb-3">
              <h2 id="live-primary-heading" className="text-lg font-bold text-ink sm:text-xl">
                {sensorLabel} · <span className="font-semibold text-ink-muted">{greenhouseScope ? `Cả nhà kính ${gh}` : `${gh} / ${zone}`}</span>
              </h2>
              <p className="mt-0.5 text-xs text-ink-muted sm:text-sm">
                24 giờ qua · Trung bình từng phút · Múi giờ nhà kính {timeZone}. Khoảng mất tín hiệu được ngắt nét rõ ràng.
              </p>
            </div>

            {primarySeriesState?.error && (
              <div className="mb-3">
                <ErrorState
                  message={`Không tải được lịch sử 24 giờ cho ${sensorLabel}: ${errorMessage(primarySeriesState.error)}`}
                  onRetry={() => primaryHistory.retrySensor(sensorType)}
                />
              </div>
            )}

            {primarySeriesState?.loading && !primarySeriesState?.data ? (
              <div className="flex h-60 items-center justify-center" aria-label="Đang tải biểu đồ 24 giờ">
                <div className="h-8 w-8 animate-spin rounded-full border-2 border-border border-t-brand-700" />
              </div>
            ) : primaryStats && primaryStats.presentCount > 0 ? (
              <>
                <dl className="mb-3 grid grid-cols-3 gap-3 border-y border-border py-2.5 text-xs">
                  <div>
                    <dt className="text-ink-muted">Trung bình</dt>
                    <dd className="mt-0.5 text-lg font-bold tabular-nums text-brand-700 sm:text-xl">
                      {number(primaryStats.avg)} <span className="text-xs font-medium text-ink-muted">{primaryUnit}</span>
                    </dd>
                  </div>
                  <div>
                    <dt className="text-ink-muted">Thấp nhất</dt>
                    <dd className="mt-0.5 text-lg font-bold tabular-nums text-ink sm:text-xl">
                      {number(primaryStats.min)} <span className="text-xs font-medium text-ink-muted">{primaryUnit}</span>
                    </dd>
                  </div>
                  <div>
                    <dt className="text-ink-muted">Cao nhất</dt>
                    <dd className="mt-0.5 text-lg font-bold tabular-nums text-ink sm:text-xl">
                      {number(primaryStats.max)} <span className="text-xs font-medium text-ink-muted">{primaryUnit}</span>
                    </dd>
                  </div>
                </dl>

                <Graph data={primaryTimeline.points} panels={primaryPanel} heightClass="h-56" />

                <div className={`mt-2.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs ${primaryStats.coverageRatio < 0.9 ? 'text-status-warning-text' : 'text-brand-700'}`}>
                  {primaryStats.coverageRatio < 0.9 && <AlertTriangle size={14} className="shrink-0" aria-hidden="true" />}
                  <span className="font-semibold">
                    {primaryStats.presentCount.toLocaleString('vi-VN')}/{primaryStats.totalMinutes.toLocaleString('vi-VN')} phút có dữ liệu
                    ({(primaryStats.coverageRatio * 100).toLocaleString('vi-VN', { maximumFractionDigits: 1 })}%)
                  </span>
                  {longestGap && (
                    <span className="text-ink-muted">
                      · Khoảng trống lớn nhất {formatInZone(longestGap.fromTs, timeZone, { withDate: true })} – {formatInZone(longestGap.toTs, timeZone, { withDate: true })} ({formatGapDuration(longestGap.minutes)})
                    </span>
                  )}
                </div>
                <p className="mt-1.5 text-[11px] text-ink-subtle">
                  Bản đo mới nhất: <strong className="text-ink">{formatInZone(primaryStats.latestTimestamp, timeZone)}</strong>
                  {primarySeriesState?.fetchedAt ? ` · Tải trang lúc: ${formatInZone(primarySeriesState.fetchedAt, timeZone, { withSeconds: true })}` : ''}
                  {primarySeriesState?.data?.truncated ? ' · Dữ liệu đã bị giới hạn điểm tối đa.' : ''}
                </p>

                <LivePrintReport
                  gh={gh}
                  zone={greenhouseScope ? '' : zone}
                  label={sensorLabel}
                  unit={primaryUnit}
                  timeZone={timeZone}
                  stats={primaryStats}
                  points={primaryTimeline.points}
                  sensorType={sensorType}
                  latestTime={primaryStats.latestTimestamp}
                />
              </>
            ) : !primarySeriesState?.error ? (
              <EmptyState title={`Không có dữ liệu ${sensorLabel} trong 24 giờ qua`} />
            ) : null}
          </section>

          <details
            className="rounded-xl border border-border bg-surface px-4 py-3 sm:px-5"
            onToggle={(e) => setSecondaryOpen(e.currentTarget.open)}
          >
            <summary className="cursor-pointer text-sm font-semibold text-ink">
              Biểu đồ khí hậu khác & tương quan 24 giờ ({gh} / {zone})
            </summary>
            <div className="mt-4 space-y-5 border-t border-border pt-4">
              {secondaryOpen && CLIMATE_TYPES.map((type) => {
                const entry = secondaryHistory.series[type];
                const def = sensors[type];
                const unit = entry?.data?.unit || def?.unit || '';
                const seriesTimeline = entry?.data && secondaryHistory.windowEnd
                  ? buildMinuteTimeline({ [type]: entry.data }, {
                    sensorTypes: [type],
                    hours: 24,
                    to: secondaryHistory.windowEnd,
                    timeZone,
                  })
                  : null;
                return (
                  <div key={type}>
                    {entry?.error ? (
                      <ErrorState
                        message={`Không tải được ${def?.label || type}: ${errorMessage(entry.error)}`}
                        onRetry={() => secondaryHistory.retrySensor(type)}
                      />
                    ) : entry?.loading && !entry?.data ? (
                      <p className="py-3 text-xs text-ink-muted">Đang tải {def?.label || type}…</p>
                    ) : seriesTimeline && seriesTimeline.stats[type].presentCount > 0 ? (
                      <Graph
                        data={seriesTimeline.points}
                        panels={[{
                          key: type,
                          label: `${def?.label || type}${unit ? ` (${unit})` : ''}`,
                          unit,
                          color: SENSOR_COLORS[type] || CHART_SERIES.primary,
                          domain: sensorDomain(unit),
                        }]}
                        heightClass="h-40"
                      />
                    ) : (
                      <p className="py-2 text-xs text-ink-subtle">Không có dữ liệu {def?.label || type} trong 24 giờ qua.</p>
                    )}
                  </div>
                );
              })}

              {secondaryOpen && (
                <Correlation
                  chartData={secondaryChartData}
                  sensors={sensors}
                  errors={secondaryErrors}
                />
              )}
            </div>
          </details>
        </div>
      )}

      {/* Liên kết cảnh báo theo đúng ngữ cảnh đang chọn */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border bg-surface px-4 py-3 text-sm">
        <span className="inline-flex items-center gap-2 text-ink-muted">
          <BellRing size={16} className="shrink-0 text-brand-700" aria-hidden="true" />
          <span>Theo dõi cảnh báo chi tiết cho phạm vi đang xem tại trang Cảnh báo.</span>
        </span>
        <Link
          to={alertsHref}
          className="font-semibold text-brand-700 hover:underline"
        >
          {alertsLabel} →
        </Link>
      </div>
    </div>
  );
};

export default Reports;
