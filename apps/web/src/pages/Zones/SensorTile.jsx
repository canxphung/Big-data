// src/pages/Zones/SensorTile.jsx
// Một cảm biến của zone đang chọn: tên, số lớn tabular-nums, StatusBadge, tuổi dữ liệu. Bấm để xem lịch sử.
import React from 'react';
import StatusBadge from '../../components/ui/StatusBadge';
import { formatAge, formatValue } from './zoneFormat';

const SensorTile = ({ sensorType, definition, reading, active, onSelect }) => {
  const stale = reading?.is_stale;
  const badgeStatus = !reading || stale ? 'unknown' : reading.status;
  const badgeLabel = !reading ? 'Chưa có' : stale ? 'Dữ liệu cũ' : null;

  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={active}
      className={`min-w-0 rounded-xl border bg-surface p-3.5 text-left transition-shadow hover:shadow-sm ${
        active ? 'border-brand-700 ring-2 ring-brand-700' : 'border-border'
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <span className="min-w-0 text-xs font-semibold text-ink-muted">
          {definition?.label || sensorType}
        </span>
        {definition?.scope === 'greenhouse' && (
          <span className="shrink-0 whitespace-nowrap rounded bg-accent-50 px-1.5 py-0.5 text-[11px] font-semibold text-accent-700">
            Nhà kính
          </span>
        )}
      </div>

      <div className={`my-2.5 flex items-baseline gap-1 tabular-nums ${reading && !stale ? 'text-ink' : 'text-ink-subtle'}`}>
        <span className="text-2xl font-bold tracking-tight">
          {formatValue(sensorType, reading?.value)}
        </span>
        <span className="text-xs font-semibold text-ink-subtle">{definition?.unit}</span>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <StatusBadge status={badgeStatus} label={badgeLabel} />
        <span className="whitespace-nowrap text-[11px] text-ink-subtle">
          {reading ? formatAge(reading.age_s) : ''}
        </span>
      </div>
    </button>
  );
};

export default SensorTile;
