import { useState } from 'react';
import { ArrowUpRight, Droplet } from 'lucide-react';
import { Select } from '../../components/ui/Field';
import { dryZones, tankOf, usable } from '../../utils/irrigation';
import { resolveConnectionStatus } from '../../utils/greenhouseService';
import { formatValue } from './zoneFormat';
import TankLevel from './TankLevel';

// Màu biểu diễn giá trị trong dải quan sát, không phải mức cảnh báo của catalog.
const ramp = ['#ffedd5', '#dff2e7', '#9be7d5', '#49bfaf', '#0f766e', '#115e59'];

export default function FieldOverview({ greenhouses, latest, sensors, onSelect, offline }) {
  const [type, setType] = useState('soil_moisture');
  const sensor = sensors[type];
  const options = Object.values(sensors).filter(s => s.scope === 'zone');
  const cell = (gh, z) => {
    if (resolveConnectionStatus(z) === 'paused') return null;
    const point = latest[gh + '/' + z.zone_id]?.readings?.[type];
    return !offline && !z.is_stale && usable(point) ? point.value : null;
  };
  const values = greenhouses.flatMap(g => g.zones.map(z => cell(g.greenhouse_id, z))).filter(Number.isFinite);
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const { rows, skipped } = dryZones(greenhouses, offline ? {} : latest, sensors);
  if (!sensor) return null;

  return (
    <section className="grid overflow-hidden rounded-xl border border-border bg-surface xl:grid-cols-[minmax(0,1fr)_20rem]" aria-label="Theo dõi tưới">
      <div className="min-w-0 p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-lg font-bold">Bản đồ nhiệt</h2>
          <div className="max-w-full">
            <Select aria-label="Chỉ số bản đồ nhiệt" value={type} onChange={e => setType(e.target.value)}>
              {options.map(s => <option key={s.sensor_type} value={s.sensor_type}>{s.label} ({s.unit})</option>)}
            </Select>
          </div>
        </div>
        {greenhouses.map(g => (
          <div key={g.greenhouse_id} className="mt-4 grid gap-2 lg:grid-cols-[11.5rem_1fr] lg:items-center">
            <div className="flex flex-wrap items-center justify-between gap-1 lg:block">
              <h3 className="text-sm font-bold lg:mb-1">{g.greenhouse_id}</h3>
              <TankLevel reading={tankOf(g, latest)} offline={offline} />
            </div>
            <div className="grid grid-cols-2 gap-1 sm:grid-cols-4">
              {g.zones.map(z => {
                const conn = resolveConnectionStatus(z);
                const value = cell(g.greenhouse_id, z);
                const index = hi === lo ? 2 : Math.round((value - lo) / (hi - lo) * (ramp.length - 1));
                const emptyLabel = conn === 'paused' ? 'Tạm ngừng' : conn === 'waiting' ? 'Chờ kết nối' : 'Thiếu số đo mới';
                return (
                  <button type="button" key={z.zone_id} onClick={() => onSelect(g.greenhouse_id, z.zone_id)}
                    aria-label={g.greenhouse_id + ' / ' + z.zone_id + (z.name ? ' (' + z.name + ')' : '') + ' · ' + (value === null ? emptyLabel : formatValue(type, value) + ' ' + sensor.unit)}
                    style={value !== null ? { backgroundColor: ramp[index], color: index >= 4 ? 'white' : '#0f172a' } : undefined}
                    className="flex min-h-16 flex-col items-start justify-center rounded-md bg-surface-muted px-3 text-left text-ink-subtle hover:ring-2 hover:ring-brand-700">
                    <span className="flex w-full justify-between text-xs font-semibold">
                      <span className="truncate">{z.zone_id}{z.name ? ` · ${z.name}` : ''}</span>
                      <ArrowUpRight size={14} className="shrink-0" />
                    </span>
                    <span className="text-lg font-bold tabular-nums">
                      {value !== null ? formatValue(type, value) : (conn === 'paused' || conn === 'waiting' ? emptyLabel : '—')}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        ))}
        <div className="mt-4 flex flex-wrap items-center gap-2 text-xs text-ink-muted">
          {values.length > 0 && <>
            {formatValue(type, lo)}
            <span className="flex overflow-hidden rounded-sm">{ramp.map(c => <span className="h-2 w-4" key={c} style={{ backgroundColor: c }} />)}</span>
            {formatValue(type, hi)} {sensor.unit}
          </>}
          <span className="ml-auto">Ô xám thiếu số đo mới</span>
        </div>
      </div>
      <div className="min-w-0 border-t border-border bg-surface-subtle p-4 sm:p-5 xl:border-t-0 xl:border-l">
        <h2 className="flex items-center gap-2 font-bold"><Droplet size={18} className="text-accent-700" />Ưu tiên kiểm tra tưới</h2>
        <p className="mt-1 text-xs leading-5 text-ink-muted">Độ ẩm đất dưới {sensors.soil_moisture?.status_rule?.normal_min}%, xếp từ thấp đến cao.</p>
        <ol className="mt-3 max-h-60 divide-y divide-border overflow-y-auto">
          {rows.map(({ gh, zone, value, urgent }, i) => (
            <li key={gh + zone}>
              <button type="button" onClick={() => onSelect(gh, zone)} className="flex w-full items-center gap-3 py-3 text-left text-sm hover:text-brand-700">
                <span className="text-xs text-ink-subtle">{i + 1}</span>
                <span className="font-semibold">{gh} / {zone}</span>
                <span className={'ml-auto font-bold tabular-nums ' + (urgent ? 'text-status-critical-text' : 'text-status-warning-text')}>
                  {urgent && 'Khẩn · '}{formatValue('soil_moisture', value)}%
                </span>
                <ArrowUpRight size={15} />
              </button>
            </li>
          ))}
        </ol>
        {!rows.length && <p className="py-3 text-sm text-ink-muted">{skipped === greenhouses.reduce((n, g) => n + g.zones.length, 0)
          ? 'Chưa đủ số đo để xếp hạng.' : 'Chưa ghi nhận zone thiếu ẩm.'}</p>}
        {skipped > 0 && <p className="mt-2 text-xs text-ink-subtle">Bỏ qua {skipped} zone thiếu dữ liệu mới, không hợp lệ hoặc phát lại.</p>}
      </div>
    </section>
  );
}
