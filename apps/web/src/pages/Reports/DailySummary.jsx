import { useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { AlertTriangle, Download, Printer } from 'lucide-react';
import Button from '../../components/ui/Button';
import {
  dayDelta,
  formatDayMonth,
  formatInZone,
  formatShortDate,
  number,
  observedLitres,
  periodSummary,
} from '../../utils/analytics';
import { saveDailyCsv } from '../../utils/reportExport';

const narrowScreen = typeof window !== 'undefined' && window.matchMedia
  ? window.matchMedia('screen and (max-width: 639px)')
  : { matches: false, addEventListener() {}, removeEventListener() {} };

function subscribe(listener) {
  narrowScreen.addEventListener('change', listener);
  return () => narrowScreen.removeEventListener('change', listener);
}

function DailyPlot({ data, flow, compact }) {
  const samples = new Map(data.stats.map(s => [s.day, flow ? observedLitres(s, data.period_s) : s.avg]));
  const span = Math.round((Date.parse(data.to_day) - Date.parse(data.from_day)) / 86400000);
  const values = [...samples.values()].filter(Number.isFinite);
  if (!values.length || span < 0) return <p className="py-4 text-sm text-ink-muted">Chưa có điểm hợp lệ để vẽ biểu đồ.</p>;
  const min = flow ? 0 : Math.min(...values);
  const max = Math.max(...values);
  const pad = max === min ? 1 : (max - min) / 8;
  const base = flow ? 0 : min - pad;
  const ceiling = max + pad;
  const width = compact ? 360 : 760;
  const effectiveSpan = Math.max(1, span);
  const intervals = Math.min(effectiveSpan, compact ? 3 : 6);
  const ticks = new Set(Array.from({ length: intervals + 1 }, (_, k) => Math.round(k * span / intervals)));
  const points = Array.from({ length: span + 1 }, (_, i) => {
    const day = new Date(Date.parse(data.from_day) + i * 86400000).toISOString().slice(0, 10);
    const v = samples.get(day);
    const x = span === 0 ? width / 2 : 66 + (width - 100) * i / span;
    const y = Number.isFinite(v) ? 140 - 120 * (v - base) / (ceiling - base) : null;
    return { day, v, x, y };
  });

  return (
    <figure className="mt-4">
      <figcaption className="text-xs font-semibold text-ink-muted">
        {flow ? 'Nước tiêu thụ ước tính theo ngày (L)' : `Trung bình theo ngày (${data.unit})`}
      </figcaption>
      <div className="overflow-x-auto">
        <svg
          viewBox={'0 0 ' + width + ' 174'}
          role="img"
          aria-label="Diễn biến theo ngày, để trống ngày thiếu dữ liệu"
          className="w-full text-[12px] tabular-nums"
        >
          {[0, 1, 2, 3].map(i => (
            <g key={i}>
              <path d={'M60 ' + (140 - i * 40) + 'H' + (width - 22)} stroke="#cbd5e1" strokeDasharray="4 4" />
              <text x="53" y={144 - i * 40} textAnchor="end" fill="#475569">
                {number(base + (ceiling - base) * i / 3)}
              </text>
            </g>
          ))}
          {points.map(({ day, x, y, v }, i) => (
            <g key={day}>
              {Number.isFinite(v) && (
                <>
                  {!flow && Number.isFinite(points[i - 1]?.v) && (
                    <line
                      x1={points[i - 1].x}
                      y1={points[i - 1].y}
                      x2={x}
                      y2={y}
                      stroke="#0f766e"
                      strokeWidth="2.2"
                    />
                  )}
                  {flow && (
                    <line
                      x1={x}
                      y1="140"
                      x2={x}
                      y2={y}
                      stroke="#0369a1"
                      strokeWidth={Math.min(24, (width - 100) * 0.7 / effectiveSpan)}
                    />
                  )}
                  <circle cx={x} cy={y} r={span > 30 ? (compact ? 1.5 : 2.2) : 3.5} fill={flow ? '#0369a1' : '#0f766e'}>
                    <title>{formatDayMonth(day)} · {number(v)} {flow ? 'L' : data.unit}</title>
                  </circle>
                </>
              )}
              {ticks.has(i) && (
                <text x={x} y="163" textAnchor="middle" fill="#475569">{formatDayMonth(day)}</text>
              )}
            </g>
          ))}
        </svg>
      </div>
    </figure>
  );
}

const pctText = (ratio) => (ratio === null || ratio === undefined
  ? '—'
  : `${(ratio * 100).toLocaleString('vi-VN', { maximumFractionDigits: 1 })}%`);

function Summary({ data, label, days, flow, compact = false, showHeader = false, showExtraDetails = true }) {
  const summary = periodSummary(data.stats, {
    days,
    fromDay: data.from_day,
    toDay: data.to_day,
    periodS: data.period_s,
    sensorType: data.sensor_type,
  });
  const { current, yesterday, delta } = dayDelta(data.stats, data.to_day);
  const deltaUnit = data.unit === '%' ? 'điểm %' : data.unit;
  const scopeText = data.zone_id ? `${data.greenhouse_id} / ${data.zone_id}` : `Cả nhà kính ${data.greenhouse_id}`;

  const headline = [
    {
      title: flow ? 'TB lưu lượng kỳ' : 'Trung bình kỳ',
      value: number(summary.avg),
      unit: data.unit,
      primary: true,
    },
    {
      title: 'Thấp nhất',
      value: number(summary.min),
      unit: data.unit,
    },
    {
      title: 'Cao nhất',
      value: number(summary.max),
      unit: data.unit,
    },
    flow
      ? {
          title: 'Tổng nước ước tính',
          value: number(summary.waterLitres),
          unit: 'L',
        }
      : {
          title: 'Đủ dữ liệu toàn kỳ',
          value: pctText(summary.periodCompleteness),
          unit: '',
          sub: `${summary.daysWithData}/${summary.totalDays} ngày có mẫu`,
        },
  ];

  const coverageTone = summary.isLowCoverage ? 'text-status-warning-text' : 'text-brand-700';

  return (
    <>
      {showHeader && (
        <div className="mb-3">
          <h2 className="text-lg font-bold text-ink sm:text-xl">
            {label} · <span className="font-semibold text-ink-muted">{scopeText}</span>
          </h2>
          <p className="mt-0.5 text-xs text-ink-muted sm:text-sm">
            {formatShortDate(data.from_day)} – {formatShortDate(data.to_day)} · {summary.totalDays} ngày · Đơn vị {data.unit} · Múi giờ {data.timezone}
          </p>
        </div>
      )}

      <dl className="grid grid-cols-2 gap-3 border-y border-border py-3 sm:grid-cols-4 print:grid-cols-4">
        {headline.map((item) => (
          <div key={item.title} className="min-w-0">
            <dt className="text-xs text-ink-muted">{item.title}</dt>
            <dd className={`mt-1 text-xl font-bold tabular-nums sm:text-2xl ${item.primary ? 'text-brand-700' : 'text-ink'}`}>
              {item.value}
              {item.unit && item.value !== '—' && (
                <span className="ml-1 text-xs font-medium text-ink-muted sm:text-sm">{item.unit}</span>
              )}
            </dd>
            {item.sub && <p className="mt-0.5 text-[11px] font-medium text-ink-muted">{item.sub}</p>}
          </div>
        ))}
      </dl>

      <div className={`mt-2.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs ${coverageTone}`}>
        {summary.isLowCoverage && <AlertTriangle size={14} className="shrink-0" aria-hidden="true" />}
        <span className="font-semibold">
          {summary.daysWithData}/{summary.totalDays} ngày có dữ liệu
          {summary.periodCompleteness !== null ? ` (${pctText(summary.periodCompleteness)} toàn kỳ)` : ''}
        </span>
        {!flow && summary.inRangeRatio !== null && (
          <span className="text-ink-muted">
            · <strong className="text-ink">{pctText(summary.inRangeRatio)}</strong> mẫu trong ngưỡng
            {summary.isLowCoverage ? ` (chỉ tính trên ${summary.daysWithData}/${summary.totalDays} ngày có mẫu)` : ''}
          </span>
        )}
        {flow && (
          <span className="text-ink-muted">
            · Ước tính từ {summary.waterDays} ngày có lưu lượng hợp lệ (không nội suy khoảng trống).
          </span>
        )}
        {summary.hasPartialToday && (
          <span className="text-ink-muted">
            · Hôm nay là số tạm
            {summary.partialComputedAt ? ` (tính lúc ${formatInZone(summary.partialComputedAt, data.timezone)})` : ''}, đang so với cả ngày hôm qua.
          </span>
        )}
      </div>

      <DailyPlot data={data} flow={flow} compact={compact} />

      {showExtraDetails && (
        <details className="mt-3 rounded-lg border border-border bg-surface-subtle px-3.5 py-2.5 text-xs">
          <summary className="cursor-pointer font-semibold text-ink">
            So sánh hôm nay với hôm qua & số liệu bổ sung
          </summary>
          <dl className="mt-3 grid grid-cols-2 gap-3 border-t border-border pt-3 sm:grid-cols-3 lg:grid-cols-5">
            <div>
              <dt className="text-ink-muted">{current?.is_partial ? 'TB hôm nay (tạm)' : 'TB hôm nay'}</dt>
              <dd className="mt-0.5 text-sm font-bold tabular-nums text-ink">{number(current?.avg)} {data.unit}</dd>
            </div>
            <div>
              <dt className="text-ink-muted">TB hôm qua</dt>
              <dd className="mt-0.5 text-sm font-bold tabular-nums text-ink">{number(yesterday?.avg)} {data.unit}</dd>
            </div>
            <div>
              <dt className="text-ink-muted">Chênh lệch</dt>
              <dd className="mt-0.5 text-sm font-bold tabular-nums text-ink">
                {Number.isFinite(delta) ? `${delta > 0 ? '+' : ''}${number(delta)} ${deltaUnit}` : '—'}
              </dd>
            </div>
            <div>
              <dt className="text-ink-muted">Tổng số mẫu</dt>
              <dd className="mt-0.5 text-sm font-bold tabular-nums text-ink">
                {summary.totalSamples.toLocaleString('vi-VN')}
                {summary.periodExpected ? ` / ${summary.periodExpected.toLocaleString('vi-VN')}` : ''}
              </dd>
            </div>
            <div>
              <dt className="text-ink-muted">P95 cao nhất</dt>
              <dd className="mt-0.5 text-sm font-bold tabular-nums text-ink">{number(summary.maxP95)} {data.unit}</dd>
            </div>
          </dl>
          <p className="mt-2.5 leading-5 text-ink-muted">
            {flow
              ? 'Lưu lượng trung bình (L/phút) khác với tổng nước ước tính (L = TB × số mẫu × chu kỳ đo / 60). Ngày thiếu không được đổi thành 0.'
              : 'Trung bình kỳ được tính theo trọng số số mẫu hợp lệ từng ngày; min/max lấy từ giá trị gốc. Tỷ lệ trong ngưỡng chỉ phản ánh các mẫu đã nhận.'}
          </p>
        </details>
      )}
    </>
  );
}

// Bản in riêng để giữ biểu đồ vector, tiếng Việt và tiêu đề lặp lại trên mỗi trang bảng.
function PrintReport({ data, label, days, flow }) {
  return createPortal(
    <article className="daily-print hidden">
      <h1 className="text-xl font-bold">SmartWater · {label}</h1>
      <p className="my-3 text-sm">
        {data.greenhouse_id} / {data.zone_id || 'Cả nhà kính'} · {data.from_day} – {data.to_day} · {data.timezone}
      </p>
      <Summary data={data} label={label} days={days} flow={flow} showExtraDetails={false} />
      <table className="mt-4 w-full text-right text-xs tabular-nums">
        <thead>
          <tr>
            {['Ngày', 'Số mẫu', 'Đủ (%)', 'Min', 'TB', 'Max', 'P95', flow ? 'Lít' : 'Trong ngưỡng (%)'].map(col => (
              <th className="py-2" key={col}>{col}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.stats.map(row => (
            <tr key={row.day} className="break-inside-avoid border-t border-border">
              <td className="py-1 text-left">{row.day}{row.is_partial ? '*' : ''}</td>
              <td>{row.count}</td>
              <td>{row.completeness == null ? '—' : number(row.completeness * 100)}</td>
              {[
                row.min,
                row.avg,
                row.max,
                row.p95,
                flow ? observedLitres(row, data.period_s) : (row.pct_in_range == null ? null : row.pct_in_range * 100),
              ].map((value, i) => <td key={i}>{number(value)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-3 text-xs">Đơn vị {data.unit}. Dấu * chỉ ngày có số liệu tạm. Dấu — chỉ dữ liệu thiếu.</p>
    </article>,
    document.body
  );
}

export default function DailySummary({
  data,
  label,
  days,
  showActions = true,
  showHeader = false,
  includePrint = true,
}) {
  const flow = data.sensor_type === 'water_flow';
  const compact = useSyncExternalStore(subscribe, () => narrowScreen.matches);
  return (
    <div className="mb-4">
      <Summary data={data} label={label} days={days} flow={flow} compact={compact} showHeader={showHeader} />
      {showActions && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button size="sm" variant="secondary" onClick={() => saveDailyCsv(data, label)}>
            <Download size={14} aria-hidden="true" />Xuất CSV ngày
          </Button>
          <Button size="sm" variant="secondary" onClick={() => window.print()}>
            <Printer size={14} aria-hidden="true" />In / Lưu PDF
          </Button>
          <span className="text-xs text-ink-muted">Chọn “Lưu dưới dạng PDF” trong hộp thoại in.</span>
        </div>
      )}
      {includePrint && <PrintReport data={data} label={label} days={days} flow={flow} />}
    </div>
  );
}
