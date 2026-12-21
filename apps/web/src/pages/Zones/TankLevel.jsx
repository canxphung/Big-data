import { Droplets, TriangleAlert } from 'lucide-react';
import { usable } from '../../utils/irrigation';
import { formatValue, statusStyle } from './zoneFormat';

export default function TankLevel({ reading, offline }) {
  const valid = !offline && usable(reading);
  const status = valid ? reading.status : 'unknown';
  const low = ['warning', 'critical'].includes(status);
  const Icon = low ? TriangleAlert : Droplets;
  const label = !valid ? 'Chờ số đo bồn' : status === 'critical' ? 'Bồn sắp cạn' : low ? 'Bồn thấp' : 'Bồn';
  return (
    <span className={'inline-flex items-center gap-1.5 rounded-lg border px-2 py-1 text-xs font-semibold tabular-nums ' + statusStyle(status).chip}>
      <Icon size={15} aria-hidden /> {label}
      {valid && <>
        <span className="relative h-2 w-8 overflow-hidden rounded-sm bg-current/15">
          <span className="absolute inset-y-0 left-0 bg-current" style={{ width: reading.value + '%' }} />
        </span>
        {formatValue('water_level', reading.value)}%
      </>}
    </span>
  );
}
