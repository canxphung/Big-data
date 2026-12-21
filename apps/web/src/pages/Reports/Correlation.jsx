import { correlate, number } from '../../utils/analytics';

const PAIRS = [
  ['temperature', 'humidity'],
  ['temperature', 'soil_moisture'],
  ['humidity', 'soil_moisture'],
];

export default function Correlation({ chartData, sensors, errors = {} }) {
  const samples = (type) => (chartData[type]?.timestamps || []).map((window_start, i) => ({
    window_start,
    avg: chartData[type].values[i],
  }));

  return (
    <div className="mt-6 border-t border-border pt-4">
      <h3 className="font-bold text-ink">Tương quan trong 24 giờ</h3>
      <p className="mt-1 text-xs leading-5 text-ink-muted">
        So sánh cố định ba cảm biến: <strong>{sensors.temperature?.label || 'Nhiệt độ'}</strong>,{' '}
        <strong>{sensors.humidity?.label || 'Độ ẩm không khí'}</strong> và{' '}
        <strong>{sensors.soil_moisture?.label || 'Độ ẩm đất'}</strong>.
        Hệ số Pearson từ −1 đến +1 chỉ tính trên các phút có đủ cặp số đo hợp lệ; không chứng minh quan hệ nhân quả.
      </p>
      <ul className="mt-3 divide-y divide-border">
        {PAIRS.map(([a, b]) => {
          const failed = errors[a] || errors[b];
          const labelA = sensors[a]?.label || a;
          const labelB = sensors[b]?.label || b;
          const { n, r } = failed ? { n: 0, r: null } : correlate(samples(a), samples(b));
          return (
            <li key={a + b} className="grid items-center gap-2 py-3 text-sm lg:grid-cols-[minmax(0,1fr)_30%_10rem]">
              <span>{labelA} × {labelB}</span>
              {failed ? (
                <span className="text-xs text-status-warning-text lg:col-span-2">
                  Chưa tính được do lỗi tải {errors[a] ? labelA : labelB}.
                </span>
              ) : r === null ? (
                <span className="text-xs text-ink-muted lg:col-span-2">
                  Cần 3 cặp trở lên và cả hai chuỗi phải có biến thiên ({n} cặp hợp lệ).
                </span>
              ) : (
                <>
                  <div className="relative h-2 rounded-sm bg-surface-muted" aria-hidden="true">
                    <span className="absolute -top-1 left-1/2 h-4 w-px bg-ink-subtle" />
                    <span
                      className={'absolute h-2 rounded-sm ' + (r >= 0 ? 'bg-brand-700' : 'bg-accent-700')}
                      style={{ left: Math.min(50, 50 + r * 50) + '%', width: Math.abs(r) * 50 + '%' }}
                    />
                  </div>
                  <span className="tabular-nums lg:text-right">
                    <b>{number(r)}</b> <span className="text-xs text-ink-muted">({number(n)} cặp)</span>
                  </span>
                </>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
