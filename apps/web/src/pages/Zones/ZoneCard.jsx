// src/pages/Zones/ZoneCard.jsx
// Thẻ tóm tắt một zone: online/stale, trạng thái nặng nhất và 4 chỉ số chính.
import React from 'react';
import { BellRing, Wifi, WifiOff } from 'lucide-react';
import StatusBadge from '../../components/ui/StatusBadge';
import { formatValue, statusStyle, worstStatus } from './zoneFormat';

const KEY_SENSORS = [
  ['temperature', 'Nhiệt độ'],
  ['humidity', 'Độ ẩm KK'],
  ['soil_moisture', 'Độ ẩm đất'],
  ['light', 'Ánh sáng'],
];

const ZoneCard = ({ zone, latest, alerts, selected = false, onSelect }) => {
  const readings = latest?.readings || {};
  const worst = worstStatus(readings);
  const style = statusStyle(worst);
  const online = !zone.is_stale;

  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={typeof selected === 'boolean' ? selected : undefined}
      className={`w-full rounded-xl border bg-surface p-4 text-left transition-shadow hover:shadow-sm ${
        selected ? 'border-brand-700 ring-2 ring-brand-700' : 'border-border'
      }`}
    >
      <div className="mb-3 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className={`h-2.5 w-2.5 rounded-full ${online ? style.dot : 'bg-border-strong'}`} aria-hidden="true" />
          <span className="font-bold text-ink">Zone {zone.zone_id}</span>
        </div>
        <span className={`inline-flex items-center gap-1 text-xs font-semibold ${online ? 'text-status-ok-text' : 'text-ink-subtle'}`}>
          {online ? <Wifi size={14} aria-hidden="true" /> : <WifiOff size={14} aria-hidden="true" />}
          <span>{online ? 'Trực tuyến' : 'Mất tín hiệu'}</span>
        </span>
      </div>

      <dl className="grid grid-cols-2 gap-x-3 gap-y-2">
        {KEY_SENSORS.map(([sensor, label]) => {
          const reading = readings[sensor];
          const isFresh = Boolean(reading && !reading.is_stale);
          return (
            <div key={sensor} className="min-w-0">
              <dt className="truncate text-xs text-ink-subtle">{label}</dt>
              <dd className={`text-sm font-bold tabular-nums ${isFresh ? 'text-ink' : 'text-ink-subtle'}`}>
                {formatValue(sensor, reading?.value)}{' '}
                <span className="text-xs font-normal text-ink-subtle">{reading?.unit || ''}</span>
              </dd>
            </div>
          );
        })}
      </dl>

      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3">
        <StatusBadge status={online ? worst : 'unknown'} label={online ? undefined : 'Dữ liệu cũ'} />
        {alerts && (
          <span
            title={`${alerts.total} cảnh báo đang mở`}
            className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-semibold tabular-nums ${
              alerts.critical
                ? 'border-status-critical-border bg-status-critical-bg text-status-critical-text'
                : 'border-status-warning-border bg-status-warning-bg text-status-warning-text'
            }`}
          >
            <BellRing size={12} aria-hidden="true" />
            <span>{alerts.total}</span>
          </span>
        )}
      </div>
    </button>
  );
};

export default ZoneCard;
