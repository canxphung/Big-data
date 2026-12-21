import React, { useCallback, useMemo, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import PageHeader from '../../components/PageHeader';
import HouseAnalysis from './HouseAnalysis';
import Correlation from './Correlation';
import Graph from '../../components/Graph';
import Button from '../../components/ui/Button';
import { Select } from '../../components/ui/Field';
import { EmptyState, ErrorState, StaleBanner } from '../../components/ui/StateBlocks';
import Tabs from '../../components/ui/Tabs';
import DailyStatsPanel from '../Zones/DailyStatsPanel';
import AlertsPanel from '../Zones/AlertsPanel';
import { useSensorData, useSensorHistory } from '../../hooks/useSensorData';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getActiveAlerts } from '../../utils/bigdataService';

const GRAPH_TYPES = ['temperature', 'soil_moisture', 'humidity'];

function mergeChartData(chartData) {
  const timestamps = [...new Set(GRAPH_TYPES.flatMap((type) => chartData[type]?.timestamps || []))].sort();
  return timestamps.map((timestamp) => {
    const point = {
      time: new Date(timestamp).toLocaleString('vi-VN', {
        day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
      }),
    };
    GRAPH_TYPES.forEach((type) => {
      const chart = chartData[type];
      const index = chart?.timestamps?.indexOf(timestamp) ?? -1;
      const key = type === 'temperature' ? 'temp' : type === 'soil_moisture' ? 'soil' : 'humidity';
      point[key] = index >= 0 ? chart.values[index] : null;
    });
    return point;
  });
}

const Reports = () => {
  const {
    catalog, greenhouses, selectedZone, selectZone, loading: topologyLoading,
    error: topologyError, refreshing,
  } = useSensorData({ autoRefresh: false });
  const [sensorType, setSensorType] = useState('soil_moisture');
  const [days, setDays] = useState(7);
  const [revision, setRevision] = useState(0);
  const gh = selectedZone?.gh;
  const zone = selectedZone?.zone;
  const history = useSensorHistory({ hours: 24, sensorTypes: GRAPH_TYPES, gh, zone, autoRefresh: false });
  const graphData = useMemo(() => mergeChartData(history.chartData), [history.chartData]);
  const fetchAlerts = useCallback(async (signal) => {
    if (!gh) return [];
    const response = await getActiveAlerts(gh, signal);
    return (response.alerts || []).map((alert) => ({ ...alert, greenhouse_id: alert.greenhouse_id || gh }));
  }, [gh]);
  const alerts = usePolling(fetchAlerts, 15000, [gh]);
  const sensors = useMemo(() => Object.fromEntries((catalog?.sensors || []).map((sensor) => [sensor.sensor_type, sensor])), [catalog]);
  const timeZone = catalog?.topology?.timezone || 'Asia/Ho_Chi_Minh';
  const definition = sensors[sensorType];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Báo cáo dữ liệu"
        description="Đối chiếu các zone, lượng nước tưới và xu hướng môi trường."
        meta={history.lastUpdated ? `Cập nhật gần nhất: ${history.lastUpdated.toLocaleString('vi-VN')}` : null}
        actions={(
          <>
            <label htmlFor="reports-zone-select" className="text-xs font-semibold text-ink-muted">
              <span className="mb-1 block">Zone</span>
              <Select
                id="reports-zone-select"
                className="min-w-44"
                value={selectedZone ? `${gh}/${zone}` : ''}
                onChange={(event) => {
                  const [nextGh, nextZone] = event.target.value.split('/');
                  selectZone(nextGh, nextZone);
                }}
                disabled={!greenhouses.length}
              >
                {!greenhouses.length && <option value="">Chưa có zone</option>}
                {greenhouses.map((greenhouse) => (
                  <optgroup key={greenhouse.greenhouse_id} label={greenhouse.greenhouse_id}>
                    {greenhouse.zones.map((item) => (
                      <option key={item.zone_id} value={`${greenhouse.greenhouse_id}/${item.zone_id}`}>
                        {greenhouse.greenhouse_id} / {item.zone_id}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </Select>
            </label>
            <Button
              type="button"
              onClick={() => { history.refresh(); alerts.refresh(); setRevision(r => r + 1); }}
              disabled={history.loading}
            >
              <RefreshCw size={15} className={history.loading || refreshing ? 'animate-spin' : ''} aria-hidden="true" />
              <span>Làm mới</span>
            </Button>
          </>
        )}
      />

      {selectedZone && (
        <section className="space-y-3" aria-label="Thống kê theo ngày">
          <Select className="lg:hidden" aria-label="Cảm biến cho thống kê ngày" value={sensorType}
            onChange={event => setSensorType(event.target.value)}>
            {Object.values(sensors).map(sensor => (
              <option key={sensor.sensor_type} value={sensor.sensor_type}>{sensor.label}</option>
            ))}
          </Select>
          <Tabs
            className="max-lg:hidden lg:grid lg:grid-cols-5 [&>button]:whitespace-normal [&>button]:px-1"
            ariaLabel="Cảm biến cho thống kê ngày"
            value={sensorType}
            onChange={setSensorType}
            tabs={(catalog?.sensors || []).map((sensor) => ({
              value: sensor.sensor_type,
              label: sensor.label,
            }))}
          />
          <DailyStatsPanel key={gh + zone + sensorType + days} range={days} onRange={setDays} revision={revision} gh={gh} zone={zone} sensorType={sensorType} definition={definition} timeZone={timeZone} />
          <HouseAnalysis key={gh + days} gh={gh} zones={greenhouses.find(g => g.greenhouse_id === gh)?.zones || []}
            zone={zone} sensors={sensors} onSelect={selectZone} days={days} revision={revision} />
        </section>
      )}

      {history.stale && <StaleBanner message="Đang hiển thị dữ liệu lịch sử đã lưu từ lần tải trước." />}
      {(topologyError || history.error) && (
        <ErrorState message={history.error || topologyError} onRetry={() => { history.refresh(); }} />
      )}

      <section className="rounded-xl border border-border bg-surface p-4 sm:p-6" aria-labelledby="report-chart">
        <h2 id="report-chart" className="text-lg font-bold text-ink">Biểu đồ cảm biến 24 giờ qua</h2>
        <p className="mb-4 text-xs text-ink-subtle">
          Trung bình từng phút trên cùng trục thời gian. Giá trị thiếu được để trống.
        </p>
        {topologyLoading || (history.loading && graphData.length === 0) ? (
          <div className="flex h-72 items-center justify-center" aria-label="Đang tải biểu đồ">
            <div className="h-9 w-9 animate-spin rounded-full border-2 border-border border-t-brand-700" />
          </div>
        ) : history.error && graphData.length === 0 ? (
          <ErrorState message={history.error} onRetry={history.refresh} />
        ) : graphData.length ? (
          <>
            <Graph data={graphData} />
            <Correlation chartData={history.chartData} sensors={sensors} />
          </>
        ) : (
          <EmptyState title="Không có dữ liệu trong 24 giờ qua" />
        )}
        {history.lastUpdated && (
          <p className="mt-3 text-xs text-ink-subtle">
            Bản đo mới nhất trong biểu đồ: {history.lastUpdated.toLocaleString('vi-VN')}
          </p>
        )}
      </section>

      {gh && (
        <section aria-label="Cảnh báo hệ thống">
          <AlertsPanel greenhouses={greenhouses} activeAlerts={alerts.data} activeError={alerts.error} greenhouseIds={[gh]}
            sensors={sensors} timeZone={timeZone} onSelectZone={selectZone} />
        </section>
      )}

      {!topologyLoading && !greenhouses.length && !topologyError && (
        <EmptyState title="Chưa có zone hoặc dữ liệu để tạo báo cáo" />
      )}
      {alerts.error && alerts.data?.length > 0 && (
        <p className="text-sm text-status-warning-text">Lần cập nhật cảnh báo gần nhất lỗi: {errorMessage(alerts.error)}</p>
      )}
    </div>
  );
};

export default Reports;
