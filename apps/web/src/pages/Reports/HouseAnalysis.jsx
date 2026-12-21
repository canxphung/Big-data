import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Droplets, Info } from 'lucide-react';
import { getDailyStats, errorMessage } from '../../utils/bigdataService';
import { formatShortDate, number, periodSummary, stability, waterSummary } from '../../utils/analytics';
import { usePolling } from '../../hooks/usePolling';
import Button from '../../components/ui/Button';
import { EmptyState, ErrorState } from '../../components/ui/StateBlocks';

const CLIMATE_TYPES = ['soil_moisture', 'temperature', 'humidity'];
const EXTRA_TYPES = [...CLIMATE_TYPES, 'water_flow'];

const pctText = (ratio) => (ratio === null || ratio === undefined
  ? '—'
  : `${(ratio * 100).toLocaleString('vi-VN', { maximumFractionDigits: 1 })}%`);

function ComparePrintReport({ gh, sensorLabel, unit, fromDay, toDay, timezone, zoneRows, flow }) {
  return createPortal(
    <article className="daily-print hidden">
      <h1 className="text-xl font-bold">SmartWater · So sánh zone · {sensorLabel}</h1>
      <p className="my-3 text-sm">{gh} · {fromDay} – {toDay} · {timezone}</p>
      <table className="mt-4 w-full text-right text-xs tabular-nums">
        <thead>
          <tr>
            <th className="py-2 text-left">Zone</th>
            <th className="py-2">Trung bình ({unit})</th>
            <th className="py-2">Min</th>
            <th className="py-2">Max</th>
            <th className="py-2">Ngày có dữ liệu</th>
            <th className="py-2">Đủ toàn kỳ (%)</th>
            <th className="py-2">{flow ? 'Lít ước tính' : 'Trong ngưỡng (%)'}</th>
          </tr>
        </thead>
        <tbody>
          {zoneRows.map(({ zoneId, summary }) => (
            <tr key={zoneId} className="break-inside-avoid border-t border-border">
              <td className="py-1.5 text-left font-semibold">{gh} / {zoneId}</td>
              <td>{number(summary.avg)}</td>
              <td>{number(summary.min)}</td>
              <td>{number(summary.max)}</td>
              <td>{summary.daysWithData}/{summary.totalDays}</td>
              <td>{summary.periodCompleteness === null ? '—' : number(summary.periodCompleteness * 100)}</td>
              <td>{flow ? number(summary.waterLitres) : (summary.inRangeRatio === null ? '—' : number(summary.inRangeRatio * 100))}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-3 text-xs">Đơn vị {unit}. Trung bình kỳ tính theo trọng số số mẫu hợp lệ; dấu — chỉ dữ liệu thiếu.</p>
    </article>,
    document.body
  );
}

export default function HouseAnalysis({
  gh,
  zones,
  zone,
  days,
  revision,
  sensors,
  sensorType = 'soil_moisture',
  onSelect,
  onDataChange = null,
  includePrint = false,
}) {
  const definition = sensors[sensorType];
  const label = definition?.label || sensorType;
  const flow = sensorType === 'water_flow';
  const greenhouseScope = definition?.scope === 'greenhouse';
  const [extrasOpen, setExtrasOpen] = useState(false);

  // Truy vấn duy nhất cho cảm biến đang chọn trên toàn nhà kính.
  const { data, error, loading, refresh } = usePolling(
    (signal) => getDailyStats({ gh, sensorType, days, signal }),
    300000,
    [gh, sensorType, days, revision]
  );

  // Các chỉ số độ ổn định & lượng nước chỉ tải khi người dùng mở mục chi tiết.
  const extras = usePolling(
    async (signal) => {
      if (!extrasOpen || greenhouseScope) return null;
      const results = await Promise.allSettled(
        EXTRA_TYPES.map((type) => getDailyStats({ gh, sensorType: type, days, signal }))
      );
      if (results.every((r) => r.status === 'rejected')) throw results[0].reason;
      return Object.fromEntries(
        results.map((result, i) => [EXTRA_TYPES[i], result.status === 'fulfilled' ? result.value : null])
      );
    },
    300000,
    [gh, days, revision, extrasOpen, greenhouseScope]
  );

  const zoneRows = useMemo(() => {
    if (!data || greenhouseScope) return [];
    const stats = data.stats || [];
    const computed = zones.map(({ zone_id: id }) => {
      const zoneStats = stats.filter((s) => s.zone_id === id);
      const summary = periodSummary(zoneStats, {
        days,
        fromDay: data.from_day,
        toDay: data.to_day,
        periodS: data.period_s,
        sensorType,
      });
      return { zoneId: id, summary };
    });
    return computed.sort((a, b) => {
      const av = Number.isFinite(a.summary.avg) ? a.summary.avg : -Infinity;
      const bv = Number.isFinite(b.summary.avg) ? b.summary.avg : -Infinity;
      return bv - av;
    });
  }, [data, zones, days, sensorType, greenhouseScope]);

  const greenhouseSummary = useMemo(() => {
    if (!data || !greenhouseScope) return null;
    return periodSummary(data.stats || [], {
      days,
      fromDay: data.from_day,
      toDay: data.to_day,
      periodS: data.period_s,
      sensorType,
    });
  }, [data, greenhouseScope, days, sensorType]);

  const maxValue = useMemo(() => {
    const finite = zoneRows.map((r) => r.summary.avg).filter(Number.isFinite);
    if (!finite.length) return 1;
    const rawMax = Math.max(...finite);
    if (data?.unit === '%') return Math.max(100, rawMax);
    return rawMax > 0 ? rawMax : 1;
  }, [zoneRows, data?.unit]);

  useEffect(() => {
    if (typeof onDataChange === 'function') {
      onDataChange(data ? { data, zoneRows, sensorType, label, flow } : null);
    }
  }, [data, zoneRows, sensorType, label, flow, onDataChange]);

  const extraRows = useMemo(() => {
    if (!extras.data) return [];
    return zones.map(({ zone_id: id }) => {
      const statsFor = (type) => extras.data?.[type]?.stats?.filter((s) => s.zone_id === id) || [];
      const water = waterSummary(statsFor('water_flow'), extras.data?.water_flow?.period_s);
      return {
        id,
        water,
        metrics: CLIMATE_TYPES.map((type) => {
          const samples = statsFor(type);
          return {
            ratio: stability(samples),
            measured: samples.filter((r) => r.count > 0).length,
          };
        }),
      };
    });
  }, [extras.data, zones]);

  if (greenhouseScope) {
    return (
      <section className="rounded-xl border border-border bg-surface p-4 sm:p-5">
        <h2 className="text-lg font-bold text-ink">{label} · Cả nhà kính {gh}</h2>
        <p className="mt-1 flex items-start gap-2 text-xs leading-5 text-ink-muted">
          <Info size={14} className="mt-0.5 shrink-0 text-brand-700" aria-hidden="true" />
          <span>Cảm biến này đo chung cho cả nhà kính {gh}, không tách riêng theo từng zone nên không có biểu đồ so sánh giữa các zone.</span>
        </p>
        {error && !data && <div className="mt-3"><ErrorState message={errorMessage(error)} onRetry={refresh} /></div>}
        {greenhouseSummary && !greenhouseSummary.isEmpty && (
          <dl className="mt-4 grid grid-cols-2 gap-3 border-y border-border py-3 sm:grid-cols-4">
            <div><dt className="text-xs text-ink-muted">Trung bình kỳ</dt><dd className="mt-1 text-xl font-bold tabular-nums text-brand-700">{number(greenhouseSummary.avg)} {data.unit}</dd></div>
            <div><dt className="text-xs text-ink-muted">Thấp nhất</dt><dd className="mt-1 text-xl font-bold tabular-nums text-ink">{number(greenhouseSummary.min)} {data.unit}</dd></div>
            <div><dt className="text-xs text-ink-muted">Cao nhất</dt><dd className="mt-1 text-xl font-bold tabular-nums text-ink">{number(greenhouseSummary.max)} {data.unit}</dd></div>
            <div><dt className="text-xs text-ink-muted">Độ đầy đủ</dt><dd className="mt-1 text-xl font-bold tabular-nums text-ink">{pctText(greenhouseSummary.periodCompleteness)}</dd><p className="text-[11px] text-ink-muted">{greenhouseSummary.daysWithData}/{greenhouseSummary.totalDays} ngày có mẫu</p></div>
          </dl>
        )}
        <div className="mt-4">
          <Button size="sm" variant="secondary" onClick={() => onSelect(gh, zone)}>
            Xem diễn biến theo ngày
          </Button>
        </div>
      </section>
    );
  }

  return (
    <div className="space-y-4">
      <section className="rounded-xl border border-border bg-surface p-4 sm:p-5">
        <div className="mb-1">
          <h2 className="text-lg font-bold text-ink sm:text-xl">
            {label} · <span className="font-semibold text-ink-muted">Nhà kính {gh}</span>
          </h2>
          <p className="mt-0.5 text-xs text-ink-muted sm:text-sm">
            {data?.from_day && data?.to_day
              ? `${formatShortDate(data.from_day)} – ${formatShortDate(data.to_day)} · `
              : ''}
            {days} ngày · Trung bình các mẫu hợp lệ, xếp từ cao xuống thấp.
            {flow ? ' Đơn vị L/phút khác với tổng nước ước tính (L).' : ''}
          </p>
        </div>

        {error && !data && <div className="mt-3"><ErrorState message={errorMessage(error)} onRetry={refresh} /></div>}
        {loading && !data && <p className="py-6 text-center text-sm text-ink-muted">Đang tải so sánh các zone…</p>}
        {data && zoneRows.every((r) => r.summary.isEmpty) && (
          <div className="mt-3">
            <EmptyState
              title={`Chưa có mẫu trong ${days} ngày gần nhất`}
              description={`Không có số đo ${label} cho nhà kính ${gh} từ ${formatShortDate(data.from_day)} đến ${formatShortDate(data.to_day)}.`}
            />
          </div>
        )}

        {data && zoneRows.length > 0 && zoneRows.some((r) => !r.summary.isEmpty) && (
          <ul className="mt-4 divide-y divide-border">
            {zoneRows.map(({ zoneId, summary }) => {
              const widthPct = Number.isFinite(summary.avg) && summary.avg > 0
                ? Math.min(100, (summary.avg / maxValue) * 100)
                : 0;
              const isCurrent = zoneId === zone;
              return (
                <li
                  key={zoneId}
                  className={`grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-2 py-3 sm:grid-cols-[7.5rem_1fr_9.5rem_auto] sm:gap-4 ${isCurrent ? 'rounded-lg bg-brand-50/60 px-2.5 -mx-2.5' : ''}`}
                >
                  <div className="min-w-0">
                    <span className="font-bold text-ink">{gh} / {zoneId}</span>
                    <div className="text-[11px] text-ink-muted">
                      {summary.daysWithData}/{summary.totalDays} ngày có mẫu
                      {summary.periodCompleteness !== null ? ` · ${pctText(summary.periodCompleteness)}` : ''}
                    </div>
                  </div>
                  <div className="order-3 col-span-2 sm:order-none sm:col-span-1">
                    <div className="h-2.5 w-full overflow-hidden rounded-full bg-surface-muted" aria-hidden="true">
                      <div
                        className={`h-full rounded-full ${flow ? 'bg-accent-700' : 'bg-brand-700'}`}
                        style={{ width: `${widthPct}%` }}
                      />
                    </div>
                    {flow && Number.isFinite(summary.waterLitres) && (
                      <p className="mt-1 text-[11px] text-ink-muted">
                        Ước tính: <strong className="text-accent-700">{number(summary.waterLitres)} L</strong> ({summary.waterDays} ngày có lưu lượng)
                      </p>
                    )}
                  </div>
                  <div className="text-right tabular-nums">
                    <span className="text-base font-bold text-ink">
                      {number(summary.avg)}
                      {Number.isFinite(summary.avg) && (
                        <span className="ml-1 text-xs font-medium text-ink-muted">{data.unit}</span>
                      )}
                    </span>
                    {!flow && summary.inRangeRatio !== null && (
                      <div className="text-[11px] text-ink-muted">{pctText(summary.inRangeRatio)} mẫu trong ngưỡng</div>
                    )}
                  </div>
                  <div className="col-span-2 flex justify-end sm:col-span-1">
                    <Button
                      size="sm"
                      variant="secondary"
                      aria-label={`Xem chi tiết ${gh} / ${zoneId}`}
                      onClick={() => onSelect(gh, zoneId)}
                      className="text-brand-700"
                    >
                      Xem chi tiết
                    </Button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
        {data && error && (
          <p className="mt-3 text-xs text-status-warning-text">
            Lần cập nhật gần nhất lỗi: {errorMessage(error)}.{' '}
            <button type="button" className="underline" onClick={refresh}>Thử lại</button>
          </p>
        )}
      </section>

      <details
        className="rounded-xl border border-border bg-surface px-4 py-3 sm:px-5"
        onToggle={(e) => setExtrasOpen(e.currentTarget.open)}
      >
        <summary className="cursor-pointer text-sm font-semibold text-ink">
          Độ ổn định, lượng nước & cách tính ({gh})
        </summary>
        <div className="mt-3 border-t border-border pt-3">
          {extras.error && !extras.data && (
            <ErrorState message={errorMessage(extras.error)} onRetry={extras.refresh} />
          )}
          {extrasOpen && extras.loading && !extras.data && (
            <p className="py-3 text-sm text-ink-muted">Đang tổng hợp độ ổn định và lượng nước…</p>
          )}
          {extras.data && (
            <>
              {EXTRA_TYPES.some((t) => !extras.data[t]) && (
                <p className="mb-2 text-xs text-status-warning-text">
                  Thiếu dữ liệu từ một số cảm biến.{' '}
                  <button type="button" className="underline" onClick={extras.refresh}>Thử lại</button>
                </p>
              )}
              <div className="overflow-x-auto">
                <table className="w-full whitespace-nowrap text-left text-xs tabular-nums sm:text-sm">
                  <thead className="bg-surface-muted text-xs text-ink-muted">
                    <tr>
                      <th className="p-2.5">Zone</th>
                      {CLIMATE_TYPES.map((type) => (
                        <th className="p-2.5" key={type}>{sensors[type]?.label || type}</th>
                      ))}
                      <th className="p-2.5">
                        <span className="inline-flex items-center gap-1"><Droplets size={13} aria-hidden="true" />Nước ước tính</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {extraRows.map(({ id, metrics, water }) => (
                      <tr key={id}>
                        <td className="p-2.5 font-semibold text-ink">{id}</td>
                        {metrics.map(({ ratio, measured }, i) => (
                          <td key={CLIMATE_TYPES[i]} className="p-2.5">
                            {ratio === null ? '—' : (
                              <span>
                                <strong>{pctText(ratio)}</strong>
                                <span className="ml-1 text-[11px] text-ink-muted">({measured}/{days} ngày)</span>
                              </span>
                            )}
                          </td>
                        ))}
                        <td className="p-2.5">
                          {water.litres === null ? '—' : (
                            <span>
                              <strong className="text-accent-700">{number(water.litres)} L</strong>
                              <span className="ml-1 text-[11px] text-ink-muted">({water.days}/{days} ngày)</span>
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
          <p className="mt-3 text-xs leading-5 text-ink-muted">
            Trung bình kỳ tính theo trọng số số mẫu hợp lệ; độ ổn định là % mẫu nằm trong ngưỡng bình thường trên các ngày có dữ liệu.
            Lượng nước (L) ước tính = lưu lượng TB × số mẫu × chu kỳ đo / 60, không lấp khoảng thiếu (số tạm hôm nay có thể chưa đủ).
          </p>
        </div>
      </details>

      {includePrint && data && zoneRows.length > 0 && (
        <ComparePrintReport
          gh={gh}
          sensorLabel={label}
          unit={data.unit}
          fromDay={data.from_day}
          toDay={data.to_day}
          timezone={data.timezone}
          zoneRows={zoneRows}
          flow={flow}
        />
      )}
    </div>
  );
}
