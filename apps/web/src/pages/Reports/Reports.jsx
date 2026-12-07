import React, { useCallback, useMemo, useState } from 'react';
import { AlertTriangle, FileText, RefreshCw } from 'lucide-react';
import Header from '../../components/Header';
import Footer from '../../components/Footer';
import Sidebar from '../../components/Sidebar';
import PageHeader from '../../components/PageHeader';
import Graph from '../../components/Graph';
import DailyStatsPanel from '../Zones/DailyStatsPanel';
import AlertsPanel from '../Zones/AlertsPanel';
import { useSensorData, useSensorHistory } from '../../hooks/useSensorData';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getAlerts } from '../../utils/bigdataService';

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
  const gh = selectedZone?.gh;
  const zone = selectedZone?.zone;
  const history = useSensorHistory({ hours: 24, sensorTypes: GRAPH_TYPES, gh, zone, autoRefresh: false });
  const graphData = useMemo(() => mergeChartData(history.chartData), [history.chartData]);
  const fetchAlerts = useCallback(async (signal) => {
    if (!gh) return [];
    const response = await getAlerts({ gh, status: 'active', limit: 500, signal });
    return (response.alerts || []).map((alert) => ({ ...alert, greenhouse_id: alert.greenhouse_id || gh }));
  }, [gh]);
  const alerts = usePolling(fetchAlerts, 15000, [gh]);
  const sensors = useMemo(() => Object.fromEntries((catalog?.sensors || []).map((sensor) => [sensor.sensor_type, sensor])), [catalog]);
  const timeZone = catalog?.topology?.timezone || 'Asia/Ho_Chi_Minh';
  const definition = sensors[sensorType];

  return (
    <div className="flex min-h-screen bg-gray-100">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0 ml-0 md:ml-64">
        <Header />
        <main className="flex-grow container mx-auto max-w-full py-6 px-4 sm:px-6 lg:px-8 space-y-6">
          <PageHeader
            title="Báo cáo dữ liệu"
            icon={FileText}
            iconClassName="text-indigo-500"
            description="Dữ liệu tổng hợp, thống kê B1 và cảnh báo Q4; không có báo cáo mẫu."
            meta={history.lastUpdated ? `Cập nhật gần nhất: ${history.lastUpdated.toLocaleString('vi-VN')}` : null}
            actions={(
              <>
                <label htmlFor="reports-zone-select" className="text-sm text-gray-600">
                  <span className="mb-1 block">Zone</span>
                  <select
                    id="reports-zone-select"
                    className="min-w-44 rounded-lg border border-gray-300 bg-white px-3 py-2 focus:ring-2 focus:ring-indigo-500"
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
                        {greenhouse.zones.map((item) => <option key={item.zone_id} value={`${greenhouse.greenhouse_id}/${item.zone_id}`}>{item.zone_id}</option>)}
                      </optgroup>
                    ))}
                  </select>
                </label>
                <button
                  type="button"
                  onClick={() => { history.refresh(); alerts.refresh(); }}
                  disabled={history.loading}
                  className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm text-white hover:bg-indigo-700 disabled:opacity-60"
                >
                  <RefreshCw size={16} className={history.loading || refreshing ? 'animate-spin' : ''} aria-hidden="true" /> Làm mới
                </button>
              </>
            )}
          />

          {(topologyError || history.error || history.stale) && (
            <div role="alert" className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
              <AlertTriangle size={18} className="mt-0.5 shrink-0" />
              <span>{history.stale ? 'Đang hiển thị dữ liệu lịch sử đã lưu từ lần tải trước. ' : ''}{history.error || topologyError}</span>
            </div>
          )}

          <section className="rounded-xl border border-gray-200 bg-white p-4 sm:p-6" aria-labelledby="report-chart">
            <h2 id="report-chart" className="text-xl font-semibold text-gray-700">Biểu đồ cảm biến 24 giờ qua</h2>
            <p className="mb-4 text-xs text-gray-500">Mỗi điểm được ghép theo timestamp đầy đủ; giá trị thiếu được để trống.</p>
            {topologyLoading || (history.loading && graphData.length === 0) ? (
              <div className="flex h-[360px] items-center justify-center" aria-label="Đang tải biểu đồ">
                <div className="h-10 w-10 animate-spin rounded-full border-b-2 border-t-2 border-indigo-500" />
              </div>
            ) : history.error && graphData.length === 0 ? (
              <div className="flex h-[360px] flex-col items-center justify-center gap-3 text-red-600">
                <AlertTriangle size={28} /><p>{history.error}</p>
                <button type="button" onClick={history.refresh} className="rounded-lg border border-red-300 px-3 py-2 text-sm hover:bg-red-50">Thử lại</button>
              </div>
            ) : graphData.length ? (
              <Graph data={graphData} title="" />
            ) : (
              <div className="flex h-[360px] items-center justify-center text-gray-500">Không có dữ liệu trong 24 giờ qua.</div>
            )}
            {history.lastUpdated && <p className="mt-2 text-xs text-gray-400">Bản đo mới nhất trong biểu đồ: {history.lastUpdated.toLocaleString('vi-VN')}</p>}
          </section>

          {selectedZone && (
            <section aria-label="Thống kê theo ngày">
              <div className="mb-3 flex gap-2 overflow-x-auto pb-1" role="tablist" aria-label="Cảm biến cho thống kê ngày">
                {(catalog?.sensors || []).map((sensor) => (
                  <button key={sensor.sensor_type} type="button" role="tab" aria-selected={sensorType === sensor.sensor_type}
                    onClick={() => setSensorType(sensor.sensor_type)}
                    className={`whitespace-nowrap rounded-lg border px-3 py-2 text-sm ${sensorType === sensor.sensor_type
                      ? 'border-indigo-600 bg-indigo-600 text-white' : 'border-gray-300 bg-white text-gray-600 hover:bg-gray-50'}`}>
                    {sensor.label}
                  </button>
                ))}
              </div>
              <DailyStatsPanel gh={gh} zone={zone} sensorType={sensorType} definition={definition} timeZone={timeZone} />
            </section>
          )}

          {gh && (
            <section aria-label="Cảnh báo hệ thống">
              <AlertsPanel activeAlerts={alerts.data} activeError={alerts.error} greenhouseIds={[gh]}
                sensors={sensors} timeZone={timeZone} onSelectZone={selectZone} />
            </section>
          )}

          {!topologyLoading && !greenhouses.length && !topologyError && (
            <div className="rounded-xl border border-gray-200 bg-white p-8 text-center text-gray-500">Chưa có zone hoặc dữ liệu để tạo báo cáo.</div>
          )}
          {alerts.error && alerts.data?.length > 0 && (
            <p className="text-sm text-amber-700">Lần cập nhật cảnh báo gần nhất lỗi: {errorMessage(alerts.error)}</p>
          )}
        </main>
        <Footer />
      </div>
    </div>
  );
};

export default Reports;
