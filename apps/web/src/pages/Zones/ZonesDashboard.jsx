// src/pages/Zones/ZonesDashboard.jsx
// Trang /bigdata — giám sát 12 zone từ pipeline Big Data: lưới zone (Redis, Spark Q5) cập nhật mỗi 5 giây, chi tiết zone
// đang chọn (10 cảm biến, bơm, lịch sử từ Cassandra/Spark Q2). Danh sách zone lấy từ API, không ghi cứng.
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Droplets, LayoutGrid, RefreshCw } from 'lucide-react';
import Sidebar from '../../components/Sidebar';
import Header from '../../components/Header';
import { useAuth } from '../../contexts/AuthContext';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getCatalog, getZoneLatest, getZones } from '../../utils/bigdataService';
import ZoneCard from './ZoneCard';
import SensorTile from './SensorTile';
import HistoryChart from './HistoryChart';
import PumpControl from './PumpControl';
import { formatValue, statusStyle, timeFormatter } from './zoneFormat';

const REFRESH_MS = 5000; // bằng trigger của Spark Q5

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

const ZonesDashboard = () => {
  const { hasRole } = useAuth();
  const canControl = hasRole('admin') || hasRole('manager');
  const { data: catalog } = usePolling(getCatalog, 0);
  const { data, error, loading, lastUpdated, refresh } = usePolling(fetchOverview, REFRESH_MS);
  const [selected, setSelected] = useState(null); // { gh, zone }
  const [sensorType, setSensorType] = useState('temperature');

  const timeZone = catalog?.topology?.timezone || 'Asia/Ho_Chi_Minh';
  const sensors = useMemo(
    () => Object.fromEntries((catalog?.sensors || []).map((s) => [s.sensor_type, s])), [catalog]);
  const greenhouses = useMemo(() => data?.zones?.greenhouses || [], [data]);

  useEffect(() => {
    if (!selected && greenhouses.length && greenhouses[0].zones.length) {
      setSelected({ gh: greenhouses[0].greenhouse_id, zone: greenhouses[0].zones[0].zone_id });
    }
  }, [greenhouses, selected]);

  const summary = useMemo(() => {
    let total = 0; let online = 0; let warning = 0; let critical = 0;
    for (const g of greenhouses) {
      for (const z of g.zones) {
        total += 1;
        if (!z.is_stale) online += 1;
        for (const reading of Object.values(data.latest[`${g.greenhouse_id}/${z.zone_id}`]?.readings || {})) {
          if (!reading || reading.is_stale || reading.scope === 'greenhouse') continue;
          if (reading.status === 'warning') warning += 1;
          if (reading.status === 'critical') critical += 1;
        }
      }
    }
    return { total, online, warning, critical };
  }, [greenhouses, data]);

  const selectedLatest = selected ? data?.latest[`${selected.gh}/${selected.zone}`] : null;
  const formatTime = timeFormatter(timeZone);
  const selectSensor = useCallback((name) => setSensorType(name), []);

  return (
    <div className="flex min-h-screen bg-gray-100">
      <Sidebar />
      <div className="flex flex-col w-full md:w-5/6 ml-0 md:ml-64">
        <Header />
        <main className="flex-grow container mx-auto py-6 px-4 sm:px-6 lg:px-8 space-y-6">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <h1 className="text-2xl sm:text-3xl font-bold text-gray-700 flex items-center">
                <LayoutGrid size={28} className="mr-3 text-indigo-500" /> Giám sát nhà kính
              </h1>
              <p className="text-sm text-gray-500 mt-1">
                Dữ liệu pipeline Big Data · cập nhật mỗi {REFRESH_MS / 1000} giây
                {lastUpdated ? ` · lần cuối ${formatTime(lastUpdated)}` : ''}
              </p>
            </div>
            <button type="button" onClick={refresh}
              className="inline-flex items-center gap-2 rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-700 hover:bg-gray-50">
              <RefreshCw size={16} className={loading ? 'animate-spin' : ''} /> Làm mới
            </button>
          </div>

          {error && (
            <div className="flex items-center gap-2 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
              <AlertTriangle size={18} />
              {data ? 'Lần cập nhật gần nhất lỗi, đang hiển thị dữ liệu trước đó: ' : 'Không tải được dữ liệu: '}
              {errorMessage(error)}
            </div>
          )}
          {data?.failed > 0 && (
            <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-2 text-sm text-amber-700">
              {data.failed} zone không tải được giá trị mới nhất ở lượt này.
            </div>
          )}

          {data && (
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              {[
                ['Zone trực tuyến', `${summary.online}/${summary.total}`, summary.online === summary.total ? 'text-emerald-600' : 'text-amber-600'],
                ['Nhà kính', greenhouses.length, 'text-gray-800'],
                ['Cảm biến cảnh báo', summary.warning, summary.warning ? 'text-amber-600' : 'text-gray-800'],
                ['Cảm biến nguy hiểm', summary.critical, summary.critical ? 'text-red-600' : 'text-gray-800'],
              ].map(([label, value, tone]) => (
                <div key={label} className="rounded-xl border border-gray-200 bg-white p-4">
                  <div className="text-xs text-gray-500">{label}</div>
                  <div className={`text-2xl font-bold ${tone}`}>{value}</div>
                </div>
              ))}
            </div>
          )}

          {loading && !data ? (
            <div className="flex justify-center py-16">
              <div className="animate-spin rounded-full h-10 w-10 border-t-2 border-b-2 border-indigo-500" />
            </div>
          ) : data && greenhouses.length === 0 ? (
            <div className="rounded-xl border border-gray-200 bg-white p-8 text-center text-gray-500">
              Chưa có zone nào gửi dữ liệu. Kiểm tra simulator/bridge và Spark (profile pipeline).
            </div>
          ) : (
            greenhouses.map((g) => {
              const anyLatest = g.zones.map((z) => data.latest[`${g.greenhouse_id}/${z.zone_id}`]).find(Boolean);
              const tank = anyLatest?.readings?.water_level;
              return (
                <section key={g.greenhouse_id}>
                  <div className="flex items-center justify-between mb-2">
                    <h2 className="text-lg font-semibold text-gray-700">Nhà kính {g.greenhouse_id}</h2>
                    {tank && (
                      <span className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs
                        ${tank.is_stale ? statusStyle('unknown').chip : statusStyle(tank.status).chip}`}>
                        <Droplets size={14} /> Bồn nước {formatValue('water_level', tank.value)}%
                      </span>
                    )}
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
                    {g.zones.map((z) => (
                      <ZoneCard key={z.zone_id} zone={z} latest={data.latest[`${g.greenhouse_id}/${z.zone_id}`]}
                        selected={selected?.gh === g.greenhouse_id && selected?.zone === z.zone_id}
                        onSelect={() => setSelected({ gh: g.greenhouse_id, zone: z.zone_id })} />
                    ))}
                  </div>
                </section>
              );
            })
          )}

          {selected && data && (
            <section className="space-y-3">
              <h2 className="text-lg font-semibold text-gray-700">
                Chi tiết {selected.gh} / {selected.zone}
                <span className="ml-2 text-xs font-normal text-gray-400">bấm vào một cảm biến để xem lịch sử</span>
              </h2>
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
                {Object.keys(sensors).map((name) => (
                  <SensorTile key={name} sensorType={name} definition={sensors[name]}
                    reading={selectedLatest?.readings?.[name]} active={sensorType === name}
                    onSelect={() => selectSensor(name)} />
                ))}
              </div>
              <div className="grid grid-cols-1 lg:grid-cols-3 gap-3">
                <div className="lg:col-span-2">
                  <HistoryChart gh={selected.gh} zone={selected.zone} sensorType={sensorType}
                    definition={sensors[sensorType]} timeZone={timeZone} />
                </div>
                <PumpControl gh={selected.gh} zone={selected.zone} canControl={canControl} timeZone={timeZone} />
              </div>
            </section>
          )}
        </main>
      </div>
    </div>
  );
};

export default ZonesDashboard;
