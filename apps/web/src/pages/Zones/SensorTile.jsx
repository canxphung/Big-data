// src/pages/Zones/SensorTile.jsx
// Một cảm biến của zone đang chọn: giá trị, trạng thái, độ mới. Bấm để xem lịch sử.
import React from 'react';
import { formatAge, formatValue, statusStyle } from './zoneFormat';

const SensorTile = ({ sensorType, definition, reading, active, onSelect }) => {
  const stale = reading?.is_stale;
  const style = reading && !stale ? statusStyle(reading.status) : statusStyle('unknown');
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={active}
      className={`min-w-0 text-left rounded-lg border p-3 bg-white transition hover:shadow focus:outline-none focus-visible:ring-2
        focus-visible:ring-indigo-400 ${active ? 'ring-2 ring-indigo-500 border-indigo-300' : 'border-gray-200'}`}
    >
      <div className="flex items-start justify-between gap-2">
        <span className="min-w-0 text-xs font-medium text-gray-500">{definition?.label || sensorType}</span>
        {definition?.scope === 'greenhouse' && (
          <span className="shrink-0 whitespace-nowrap text-[10px] uppercase tracking-wide text-indigo-600 bg-indigo-50 rounded px-1">Nhà kính</span>
        )}
      </div>
      <div className={`mt-1 text-xl font-bold ${reading && !stale ? 'text-gray-800' : 'text-gray-400'}`}>
        {formatValue(sensorType, reading?.value)}
        <span className="ml-1 text-sm font-normal text-gray-500">{definition?.unit}</span>
      </div>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-1.5">
        <span className={`whitespace-nowrap text-xs rounded-full border px-2 py-0.5 ${style.chip}`}>
          {!reading ? 'Chưa có dữ liệu' : stale ? 'Dữ liệu cũ' : style.label}
        </span>
        <span className="whitespace-nowrap text-[11px] text-gray-400">{reading ? formatAge(reading.age_s) : ''}</span>
      </div>
    </button>
  );
};

export default SensorTile;
