import { useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { Download, Printer } from 'lucide-react';
import Button from '../../components/ui/Button';
import { dailyCsv, dayDelta, number, observedLitres, stability, waterSummary } from '../../utils/analytics';

function saveCsv(data, label) {
  const url = URL.createObjectURL(new Blob([dailyCsv(data, label)], { type: 'text/csv;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = [data.greenhouse_id, data.zone_id || 'all', data.sensor_type, data.from_day, data.to_day].join('_') + '.csv';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const dateLabel = day => day.slice(5).split('-').reverse().join('/');
const narrowScreen = window.matchMedia('screen and (max-width: 639px)');
function subscribe(listener) {
  narrowScreen.addEventListener('change', listener);
  return () => narrowScreen.removeEventListener('change', listener);
}

function DailyPlot({ data, flow, compact }) {
  const samples = new Map(data.stats.map(s => [s.day, flow ? observedLitres(s, data.period_s) : s.avg]));
  const span = Math.round((Date.parse(data.to_day) - Date.parse(data.from_day)) / 86400000);
  const values = [...samples.values()].filter(Number.isFinite);
  if (!values.length || !(span > 0)) return <p className="py-4 text-sm">Chưa có điểm hợp lệ để vẽ biểu đồ.</p>;
  const min = flow ? 0 : Math.min(...values);
  const max = Math.max(...values);
  const pad = max === min ? 1 : (max - min) / 8;
  const base = flow ? 0 : min - pad;
  const ceiling = max + pad;
  const width = compact ? 360 : 760;
  const intervals = compact ? 3 : 6;
  const ticks = new Set(Array.from({ length: intervals + 1 }, (_, k) => Math.round(k * span / intervals)));
  const points = Array.from({ length: span + 1 }, (_, i) => {
    const day = new Date(Date.parse(data.from_day) + i * 86400000).toISOString().slice(0, 10);
    const v = samples.get(day);
    return { day, v, x: 66 + (width - 100) * i / span, y: 140 - 120 * (v - base) / (ceiling - base) };
  });
  return (
    <figure className="mt-4">
      <figcaption className="text-xs font-semibold text-ink-muted">{flow ? 'Nước tiêu thụ ước tính (L)' : 'Trung bình ngày (' + data.unit + ')'}</figcaption>
      <div className="overflow-x-auto">
        <svg viewBox={'0 0 ' + width + ' 174'} role="img" aria-label="Diễn biến theo ngày, để trống ngày thiếu dữ liệu"
          className="w-full text-[12px] tabular-nums">
          {[0, 1, 2, 3].map(i => (
            <g key={i}>
              <path d={'M60 ' + (140 - i * 40) + 'H' + (width - 22)} stroke="#cbd5e1" strokeDasharray="4 4" />
              <text x="53" y={144 - i * 40} textAnchor="end" fill="#475569">{number(base + (ceiling - base) * i / 3)}</text>
            </g>
          ))}
          {points.map(({ day, x, y, v }, i) => (
            <g key={day}>
              {Number.isFinite(v) && <>
                {!flow && Number.isFinite(points[i - 1]?.v) &&
                  <line x1={points[i - 1].x} y1={points[i - 1].y} x2={x} y2={y} stroke="#0f766e" strokeWidth="2" />}
                {flow && <line x1={x} y1="140" x2={x} y2={y} stroke="#0369a1" strokeWidth={Math.min(22, (width - 100) * 0.7 / span)} />}
                <circle cx={x} cy={y} r={span > 30 ? (compact ? 1 : 2) : 3.5} fill={flow ? '#0369a1' : '#0f766e'}>
                  <title>{dateLabel(day)} · {number(v)} {flow ? 'L' : data.unit}</title>
                </circle>
              </>}
              {ticks.has(i) &&
                <text x={x} y="163" textAnchor="middle" fill="#475569">{dateLabel(day)}</text>}
            </g>
          ))}
        </svg>
      </div>
    </figure>
  );
}

function Summary({ data, flow, compact = false }) {
  const { current, yesterday, delta } = dayDelta(data.stats, data.to_day);
  const score = stability(data.stats);
  const water = waterSummary(data.stats, data.period_s);
  const unit = data.unit === '%' ? 'điểm %' : data.unit;
  const columns = [
    [current?.is_partial ? 'TB hôm nay (tạm)' : 'TB hôm nay', number(current?.avg) + ' ' + data.unit],
    ['TB hôm qua', number(yesterday?.avg) + ' ' + data.unit],
    ['Chênh lệch', Number.isFinite(delta) ? (delta > 0 ? '+' : '') + number(delta) + ' ' + unit : '—'],
    flow ? ['Tổng ước tính', number(water.litres) + ' L'] : ['Trong ngưỡng', score === null ? '—' : number(score * 100) + '%'],
  ];
  return (
    <>
      <dl className="grid grid-cols-2 gap-3 border-y border-border py-3 text-xs sm:grid-cols-4 print:grid-cols-4">
        {columns.map(([title, value]) => <div key={title}>
          <dt className="text-ink-muted">{title}</dt>
          <dd className="mt-1 text-lg font-bold tabular-nums">{value}</dd>
        </div>)}
      </dl>
      <DailyPlot data={data} flow={flow} compact={compact} />
      <p className="mt-1 text-xs leading-5 text-ink-muted">
        {flow ? 'Ước tính theo lưu lượng trung bình × số mẫu × chu kỳ đo, bỏ qua khoảng thiếu. Có số đo trong ' + water.days + ' ngày. '
          : 'Tỷ lệ trong ngưỡng được tính theo số mẫu từng ngày. '}
        {current?.is_partial && 'Số tạm hôm nay được so với cả ngày hôm qua.'}
      </p>
    </>
  );
}

// Bản in riêng để giữ biểu đồ vector, tiếng Việt và tiêu đề lặp lại trên mỗi trang bảng.
function PrintReport({ data, label, flow }) {
  return createPortal(
    <article className="daily-print hidden">
      <h1 className="text-xl font-bold">SmartWater · {label}</h1>
      <p className="my-3 text-sm">
        {data.greenhouse_id} / {data.zone_id || 'Cả nhà kính'} · {data.from_day} – {data.to_day} · {data.timezone}
      </p>
      <Summary data={data} flow={flow} />
      <table className="mt-4 w-full text-right text-xs tabular-nums">
        <thead><tr>{['Ngày', 'Số mẫu', 'Đủ (%)', 'Min', 'TB', 'Max', 'P95', flow ? 'Lít' : 'Trong ngưỡng (%)'].map(col =>
          <th className="py-2" key={col}>{col}</th>)}</tr></thead>
        <tbody>{data.stats.map(row => (
          <tr key={row.day} className="break-inside-avoid border-t border-border">
            <td className="py-1">{row.day}{row.is_partial ? '*' : ''}</td>
            <td>{row.count}</td><td>{row.completeness == null ? '—' : number(row.completeness * 100)}</td>
            {[row.min, row.avg, row.max, row.p95, flow ? observedLitres(row, data.period_s)
              : row.pct_in_range == null ? null : row.pct_in_range * 100].map((value, i) => <td key={i}>{number(value)}</td>)}
          </tr>
        ))}</tbody>
      </table>
      <p className="mt-3 text-xs">Đơn vị {data.unit}. Dấu * chỉ ngày có số liệu tạm. Dấu — chỉ dữ liệu thiếu.</p>
    </article>, document.body);
}

export default function DailySummary({ data, label }) {
  const flow = data.sensor_type === 'water_flow';
  const compact = useSyncExternalStore(subscribe, () => narrowScreen.matches);
  return (
    <div className="mb-4">
      <Summary data={data} flow={flow} compact={compact} />
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button size="sm" variant="secondary" onClick={() => saveCsv(data, label)}><Download size={14} />Xuất CSV</Button>
        <Button size="sm" variant="secondary" onClick={() => window.print()}><Printer size={14} />In / Lưu PDF</Button>
        <span className="text-xs text-ink-muted">Chọn “Lưu dưới dạng PDF” trong hộp thoại in.</span>
      </div>
      <PrintReport data={data} label={label} flow={flow} />
    </div>
  );
}
