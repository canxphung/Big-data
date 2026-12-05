// src/pages/Zones/ZoneCard.jsx
// Thẻ tóm tắt một zone: online/stale, trạng thái nặng nhất và 4 chỉ số chính.
import React from 'react';
import { BellRing, Wifi, WifiOff } from 'lucide-react';
import { formatValue, statusStyle, worstStatus } from './zoneFormat';

const KEY_SENSORS = [
  ['temperature', 'Nhiệt độ'],
  ['humidity', 'Độ ẩm KK'],
  ['soil_moisture', 'Độ ẩm đất'],
  ['light', 'Ánh sáng'],
];

const ZoneCard = ({ zone, latest, alerts, selected, onSelect }) => {
  const readings = latest?.readings || {};
  const worst = worstStatus(readings);
  const style = statusStyle(worst);
  const online = !zone.is_stale;

  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={`text-left w-full rounded-xl border bg-white p-4 shadow-sm transition hover:shadow-md focus:outline-none
        focus-visible:ring-2 focus-visible:ring-indigo-400 ${selected ? 'ring-2 ring-indigo-500 border-indigo-300' : 'border-gray-200'}`}
    >
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <span className={`h-2.5 w-2.5 rounded-full ${online ? style.dot : 'bg-gray-300'}`} />
          <span className="font-semibold text-gray-800">Zone {zone.zone_id}</span>
        </div>
        <span className={`flex items-center gap-1 text-xs ${online ? 'text-emerald-600' : 'text-gray-400'}`}>
          {online ? <Wifi size={14} /> : <WifiOff size={14} />}
          {online ? 'Trực tuyến' : 'Mất tín hiệu'}
        </span>
      </div>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-2">
        {KEY_SENSORS.map(([sensor, label]) => {
          const reading = readings[sensor];
          const tone = reading && !reading.is_stale ? statusStyle(reading.status).chip : 'text-gray-400';
          return (
            <div key={sensor} className="min-w-0">
              <dt className="text-xs text-gray-500 truncate">{label}</dt>
              <dd className={`text-sm font-semibold rounded px-1 -mx-1 inline-block ${reading ? tone : 'text-gray-400'}`}>
                {formatValue(sensor, reading?.value)} <span className="font-normal text-xs">{reading?.unit || ''}</span>
              </dd>
            </div>
          );
        })}
      </dl>
      <div className="mt-3 flex items-center justify-between gap-2">
        <span className={`text-xs inline-block rounded-full border px-2 py-0.5 ${online ? style.chip : statusStyle('unknown').chip}`}>
          {online ? style.label : 'Không có dữ liệu mới'}
        </span>
        {alerts && (
          <span title={`${alerts.total} cảnh báo đang mở`}
            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium
              ${alerts.critical ? 'bg-red-100 text-red-700' : 'bg-amber-100 text-amber-700'}`}>
            <BellRing size={12} /> {alerts.total}
          </span>
        )}
      </div>
    </button>
  );
};

export default ZoneCard;
