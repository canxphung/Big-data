import React, { useCallback } from 'react';
import { Activity, AlertTriangle, CheckCircle, Clock, RefreshCw, Wifi, WifiOff } from 'lucide-react';
import Header from '../../components/Header';
import Footer from '../../components/Footer';
import Sidebar from '../../components/Sidebar';
import PageHeader from '../../components/PageHeader';
import NotificationButton from '../../components/NotificationButton';
import DevicesCard from '../Devices/DevicesCard';
import { useSensorData } from '../../hooks/useSensorData';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getAlerts } from '../../utils/bigdataService';
import { sensorCards } from '../../utils/sensorPresentation';
import { formatAlertMessage, formatRuleLabel, statusStyle } from '../Zones/zoneFormat';

const Home = () => {
  const {
    sensors, catalog, greenhouses, selectedZone, selectZone, loading, refreshing, error,
    refresh, lastUpdated, stale, empty, getOverallStatus,
  } = useSensorData({ autoRefresh: true, refreshInterval: 30000 });
  const gh = selectedZone?.gh;
  const fetchAlerts = useCallback(async (signal) => {
    if (!gh) return [];
    const response = await getAlerts({ gh, status: 'active', limit: 100, signal });
    return response.alerts || [];
  }, [gh]);
  const alerts = usePolling(fetchAlerts, 15000, [gh]);
  const cards = sensorCards(catalog, sensors);
  const catalogSensors = Object.fromEntries((catalog?.sensors || []).map((item) => [item.sensor_type, item]));
  const overallStatus = getOverallStatus();
  const criticalAlerts = (alerts.data || []).filter((alert) => alert.severity === 'critical').length;
  const alertNotifications = (alerts.data || []).map((alert) => ({
    id: alert.alert_id,
    title: `${formatRuleLabel(alert.rule || alert.alert_type)} · ${alert.zone_id || gh}`,
    message: formatAlertMessage(alert, catalogSensors) || statusStyle(alert.severity).label,
    time: alert.started_at ? new Date(alert.started_at).toLocaleString('vi-VN') : '',
  }));
  const selectedLabel = selectedZone ? `${selectedZone.gh} / ${selectedZone.zone}` : 'Chưa chọn zone';

  const summary = error
    ? { label: 'Không thể cập nhật dữ liệu', detail: error, style: 'border-red-200 bg-red-50 text-red-700', icon: WifiOff }
    : stale
      ? { label: 'Dữ liệu đã cũ', detail: 'Giá trị dưới đây là bản gần nhất, không phải số đo hiện tại.', style: 'border-amber-200 bg-amber-50 text-amber-700', icon: Clock }
      : criticalAlerts
        ? { label: `${criticalAlerts} cảnh báo nguy hiểm đang mở`, detail: 'Trạng thái lấy từ Spark Q4.', style: 'border-red-200 bg-red-50 text-red-700', icon: AlertTriangle }
        : overallStatus === 'warning' || (alerts.data || []).length
          ? { label: 'Có cảnh báo cần theo dõi', detail: `${(alerts.data || []).length} cảnh báo đang mở tại nhà kính này.`, style: 'border-amber-200 bg-amber-50 text-amber-700', icon: AlertTriangle }
          : empty
            ? { label: 'Chưa có dữ liệu', detail: 'Không có zone hoặc bản đo để hiển thị.', style: 'border-gray-200 bg-gray-50 text-gray-600', icon: Clock }
            : { label: 'Dữ liệu đang được cập nhật', detail: 'Trạng thái và màu sắc do backend xác định.', style: 'border-emerald-200 bg-emerald-50 text-emerald-700', icon: CheckCircle };
  const SummaryIcon = summary.icon;

  return (
    <div className="flex min-h-screen bg-gray-100">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0 ml-0 md:ml-64">
        <Header actions={<NotificationButton items={alertNotifications} title="Cảnh báo đang mở" emptyText="Không có cảnh báo đang mở" />} />
        <main className="flex-grow p-4 sm:p-6">
          <PageHeader
            title="Tổng quan nhà kính"
            description="Theo dõi nhanh các chỉ số chính và cảnh báo đang mở theo zone."
            meta={(
              <>
                {error ? <WifiOff size={16} aria-hidden="true" /> : <Wifi size={16} aria-hidden="true" />}
                <span>{selectedLabel}</span>
                <span>{lastUpdated ? `· đo gần nhất ${lastUpdated.toLocaleString('vi-VN')}` : '· chưa có thời điểm đo'}</span>
              </>
            )}
            actions={(
              <>
                <label htmlFor="home-zone-select" className="text-sm text-gray-600">
                  <span className="mb-1 block">Zone</span>
                  <select
                    id="home-zone-select"
                    className="min-w-44 rounded-lg border border-gray-300 bg-white px-3 py-2 focus:ring-2 focus:ring-brand-500"
                    value={selectedZone ? `${selectedZone.gh}/${selectedZone.zone}` : ''}
                    onChange={(event) => {
                      const [nextGh, nextZone] = event.target.value.split('/');
                      selectZone(nextGh, nextZone);
                    }}
                    disabled={!greenhouses.length}
                  >
                    {!greenhouses.length && <option value="">Chưa có zone</option>}
                    {greenhouses.map((greenhouse) => (
                      <optgroup key={greenhouse.greenhouse_id} label={greenhouse.greenhouse_id}>
                        {greenhouse.zones.map((zone) => (
                          <option key={zone.zone_id} value={`${greenhouse.greenhouse_id}/${zone.zone_id}`}>{zone.zone_id}</option>
                        ))}
                      </optgroup>
                    ))}
                  </select>
                </label>
                <button
                  type="button"
                  onClick={refresh}
                  disabled={refreshing}
                  className="inline-flex items-center gap-2 rounded-lg bg-brand-600 px-4 py-2 text-sm text-white hover:bg-brand-700 disabled:opacity-60"
                >
                  <RefreshCw size={16} className={refreshing ? 'animate-spin' : ''} aria-hidden="true" />
                  {refreshing ? 'Đang cập nhật' : 'Làm mới'}
                </button>
              </>
            )}
          />

          <div role="status" className={`mb-6 flex items-start gap-3 rounded-xl border p-4 ${summary.style}`}>
            <SummaryIcon size={22} className="mt-0.5 shrink-0" />
            <div><p className="font-semibold">{summary.label}</p><p className="text-sm mt-0.5">{summary.detail}</p></div>
          </div>

          {loading ? (
            <div className="flex justify-center py-16" aria-label="Đang tải dữ liệu">
              <div className="h-10 w-10 animate-spin rounded-full border-b-2 border-t-2 border-blue-600" />
            </div>
          ) : (
            <>
              <section aria-labelledby="home-sensors">
                <div className="mb-3 flex items-center justify-between">
                  <h2 id="home-sensors" className="text-lg font-semibold text-gray-700">Cảm biến chính</h2>
                  <span className="text-xs font-medium text-gray-500">{statusStyle(overallStatus).label}</span>
                </div>
                {cards.some((card) => card.value !== null) ? (
                  <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
                    {cards.map((card) => <div key={card.type} className="h-60"><DevicesCard {...card} /></div>)}
                  </div>
                ) : (
                  <div className="rounded-xl border border-gray-200 bg-white p-8 text-center text-gray-500">Chưa có bản đo cho zone này.</div>
                )}
              </section>

              <section className="mt-6 rounded-xl border border-gray-200 bg-white p-4 sm:p-6" aria-labelledby="home-alerts">
                <h2 id="home-alerts" className="mb-4 flex items-center gap-2 text-lg font-semibold text-gray-700">
                  <Activity size={20} className="text-blue-500" /> Cảnh báo đang mở
                </h2>
                {alerts.error && !(alerts.data || []).length ? (
                  <p className="text-sm text-red-600">Không tải được cảnh báo: {errorMessage(alerts.error)}</p>
                ) : (alerts.data || []).length === 0 ? (
                  <p className="py-4 text-center text-sm text-gray-500">Không có cảnh báo đang mở.</p>
                ) : (
                  <ul className="space-y-2">
                    {alerts.data.map((alert) => {
                      const tone = statusStyle(alert.severity);
                      return (
                        <li key={alert.alert_id} className={`rounded-lg border p-3 text-sm ${tone.chip}`}>
                          <div className="flex flex-wrap justify-between gap-2">
                            <span className="font-semibold">{formatRuleLabel(alert.rule || alert.alert_type)}</span>
                            <span>{alert.zone_id || gh}</span>
                          </div>
                          <p className="mt-1">{formatAlertMessage(alert, catalogSensors) || tone.label}</p>
                          <p className="mt-1 text-xs opacity-75">Bắt đầu: {alert.started_at ? new Date(alert.started_at).toLocaleString('vi-VN') : '—'}</p>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>
            </>
          )}
        </main>
        <Footer />
      </div>
    </div>
  );
};

export default Home;
