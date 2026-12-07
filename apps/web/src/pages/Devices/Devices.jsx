import React, { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Clock, RefreshCw, Wifi, WifiOff } from 'lucide-react';
import Header from '../../components/Header';
import Footer from '../../components/Footer';
import Sidebar from '../../components/Sidebar';
import PageHeader from '../../components/PageHeader';
import DevicesCard from './DevicesCard';
import HistoryChart from '../Zones/HistoryChart';
import { useSensorData } from '../../hooks/useSensorData';
import { sensorCards } from '../../utils/sensorPresentation';

const Devices = () => {
  const {
    sensors, catalog, greenhouses, selectedZone, selectZone, loading, refreshing, error,
    refresh, lastUpdated, stale, connectionStatus,
  } = useSensorData({ autoRefresh: true, refreshInterval: 30000 });
  const [selectedChart, setSelectedChart] = useState('temperature');
  const sensorTypes = useMemo(() => (catalog?.sensors || []).map((sensor) => sensor.sensor_type), [catalog]);
  const cards = sensorCards(catalog, sensors, sensorTypes);
  const definition = (catalog?.sensors || []).find((sensor) => sensor.sensor_type === selectedChart);
  const timeZone = catalog?.topology?.timezone || 'Asia/Ho_Chi_Minh';

  useEffect(() => {
    if (sensorTypes.length && !sensorTypes.includes(selectedChart)) setSelectedChart(sensorTypes[0]);
  }, [sensorTypes, selectedChart]);

  return (
    <div className="flex min-h-screen bg-gray-100">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0 ml-0 md:ml-64">
        <Header />
        <main className="flex-grow container mx-auto max-w-full py-6 px-4 sm:px-6">
          <PageHeader
            title="Giám sát thiết bị"
            description="Giá trị mới nhất và lịch sử 10 cảm biến theo zone."
            meta={(
              <>
                {connectionStatus === 'error' ? <WifiOff size={16} aria-hidden="true" /> : connectionStatus === 'stale' ? <Clock size={16} aria-hidden="true" /> : <Wifi size={16} aria-hidden="true" />}
                <span>{selectedZone ? `${selectedZone.gh} / ${selectedZone.zone}` : 'Chưa có zone'}</span>
                {lastUpdated && <span>· số đo lúc {lastUpdated.toLocaleString('vi-VN')}</span>}
              </>
            )}
            actions={(
              <>
                <label htmlFor="devices-zone-select" className="text-sm text-gray-600">
                  <span className="mb-1 block">Zone</span>
                  <select
                    id="devices-zone-select"
                    className="min-w-44 rounded-lg border border-gray-300 bg-white px-3 py-2 focus:ring-2 focus:ring-brand-500"
                    value={selectedZone ? `${selectedZone.gh}/${selectedZone.zone}` : ''}
                    onChange={(event) => {
                      const [gh, zone] = event.target.value.split('/');
                      selectZone(gh, zone);
                    }}
                    disabled={!greenhouses.length}
                  >
                    {!greenhouses.length && <option value="">Chưa có zone</option>}
                    {greenhouses.map((greenhouse) => (
                      <optgroup key={greenhouse.greenhouse_id} label={greenhouse.greenhouse_id}>
                        {greenhouse.zones.map((zone) => <option key={zone.zone_id} value={`${greenhouse.greenhouse_id}/${zone.zone_id}`}>{zone.zone_id}</option>)}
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
                  <RefreshCw size={16} className={refreshing ? 'animate-spin' : ''} aria-hidden="true" /> Làm mới
                </button>
              </>
            )}
          />

          {error && (
            <div role="alert" className="mb-4 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
              <AlertTriangle size={18} className="mt-0.5 shrink-0" />
              <span>{sensors && Object.keys(sensors).length ? `Lần cập nhật gần nhất lỗi; đang hiển thị dữ liệu trước: ${error}` : error}</span>
            </div>
          )}
          {stale && (
            <div role="status" className="mb-4 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-700">
              Dữ liệu đã cũ. Không coi các giá trị dưới đây là trạng thái hiện tại của thiết bị.
            </div>
          )}

          {loading ? (
            <div className="flex justify-center py-16" aria-label="Đang tải dữ liệu thiết bị">
              <div className="h-10 w-10 animate-spin rounded-full border-b-2 border-t-2 border-blue-600" />
            </div>
          ) : cards.length === 0 || cards.every((card) => card.value === null) ? (
            <div className="rounded-xl border border-gray-200 bg-white p-8 text-center text-gray-500">Chưa có dữ liệu cảm biến cho zone này.</div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
              {cards.map((card) => <div key={card.type} className="h-60"><DevicesCard {...card} /></div>)}
            </div>
          )}

          {selectedZone && sensorTypes.length > 0 && (
            <section className="mt-6" aria-label="Lịch sử cảm biến">
              <div className="mb-3 flex gap-2 overflow-x-auto pb-1" role="tablist" aria-label="Chọn cảm biến">
                {sensorTypes.map((type) => {
                  const sensor = catalog.sensors.find((item) => item.sensor_type === type);
                  return (
                    <button key={type} type="button" role="tab" aria-selected={selectedChart === type}
                      onClick={() => setSelectedChart(type)}
                      className={`whitespace-nowrap rounded-lg border px-3 py-2 text-sm ${selectedChart === type
                        ? 'border-blue-600 bg-blue-600 text-white' : 'border-gray-300 bg-white text-gray-600 hover:bg-gray-50'}`}>
                      {sensor?.label || type}
                    </button>
                  );
                })}
              </div>
              <HistoryChart gh={selectedZone.gh} zone={selectedZone.zone} sensorType={selectedChart}
                definition={definition} timeZone={timeZone} />
            </section>
          )}
        </main>
        <Footer />
      </div>
    </div>
  );
};

export default Devices;
