import React from "react";
import { AlertTriangle, Check, Clock3, Droplets, Waves } from "lucide-react";
import Button from "../../components/ui/Button";
import {
  coverage,
  delta,
  duration,
  efficiency,
  formatDateTime,
  inspectionLabel,
  litres,
  moisture,
  number,
  percentChange,
  ratioPercent,
  runStateLabel,
  shortDay,
} from "../../utils/irrigationAnalyticsFormat";

function countPair(part, total) {
  if (!Number.isFinite(part) || !Number.isFinite(total)) return "—";
  return `${number(part, 0)}/${number(total, 0)}`;
}

export function SourceWarnings({ report }) {
  const entries = Object.entries(report?.data_quality?.source_errors || {});
  const limited = Boolean(report?.data_quality?.raw_detail_limited);
  const truncated = Boolean(report?.data_quality?.audit_truncated);
  if (!entries.length && !limited && !truncated) return null;
  return (
    <div role="status" className="rounded-lg border border-status-warning-border bg-status-warning-bg px-4 py-3 text-sm text-status-warning-text">
      <div className="flex items-start gap-2">
        <AlertTriangle size={18} className="mt-0.5 shrink-0" aria-hidden="true" />
        <div>
          <p className="font-semibold">Báo cáo có phần dữ liệu chưa đầy đủ</p>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-xs">
            {entries.map(([source, message]) => (
              <li key={source}>{message}. Các số phụ thuộc nguồn này được để trống, không quy thành 0.</li>
            ))}
            {truncated && <li>Số lần chạy trong chỉ mục Audit Log vượt ngưỡng quét an toàn của một truy vấn; hãy thu hẹp bộ lọc hoặc kiểm tra lại.</li>}
            {limited && <li>Một số lần tưới hoặc tuần đã chọn quá {report.data_quality.raw_retention_days} ngày lưu bản ghi thô. Tổng hợp ngày còn có vẫn hiển thị; chi tiết trước/sau bị loại.</li>}
          </ul>
        </div>
      </div>
    </div>
  );
}

export function SummaryMetrics({ report, print = false }) {
  const summary = report.summary;
  const comparison = report.comparison?.metrics || {};
  const auditFailed = Boolean(report.data_quality?.source_errors?.audit);
  const statsFailed = Boolean(report.data_quality?.source_errors?.daily_stats);
  const metrics = [
    {
      label: "Nước qua cảm biến",
      value: litres(summary.sensor_water_litres),
      sub: statsFailed ? "Nguồn thống kê ngày lỗi" : `${number(summary.measured_days, 0)}/7 ngày có mẫu`,
      change: comparison.sensor_water_litres,
      icon: Waves,
    },
    {
      label: "Nước lúc bơm chạy",
      value: litres(summary.pump_water_litres),
      sub: auditFailed ? "Nguồn nhật ký lỗi" : "Tích phân theo từng lần chạy",
      change: comparison.pump_water_litres,
      icon: Droplets,
    },
    {
      label: "Tổng giờ bơm thực",
      value: duration(summary.total_duration_s),
      sub: auditFailed ? "Nguồn nhật ký lỗi" : `${number(summary.run_count, 0)} lần bắt đầu trong tuần`,
      change: comparison.total_duration_s,
      icon: Clock3,
    },
    {
      label: "Lần đủ dữ liệu",
      value: countPair(summary.sufficient_runs, summary.run_count),
      sub: auditFailed ? "Nguồn nhật ký lỗi" : "Đủ độ phủ và không chồng cửa sổ",
      icon: Check,
    },
    {
      label: "Cần kiểm tra",
      value: number(summary.inspection_count, 0),
      sub: auditFailed ? "Nguồn nhật ký lỗi" : "Theo tiêu chí demo",
      icon: AlertTriangle,
      attention: Number.isFinite(summary.inspection_count) && summary.inspection_count > 0,
    },
    {
      label: "Mức tăng ẩm trên lít",
      value: efficiency(summary.efficiency_pp_per_litre, auditFailed ? "source_unavailable" : null),
      sub: auditFailed ? "Nguồn nhật ký lỗi" : `${number(summary.ranking_eligible_runs, 0)} lần vào chỉ số`,
      compact: !Number.isFinite(summary.efficiency_pp_per_litre),
    },
  ];
  const gridClass = print ? "grid-cols-3" : "grid-cols-2 sm:grid-cols-3 xl:grid-cols-6";
  return (
    <dl className={`grid bg-surface ${gridClass}`}>
      {metrics.map(({ label, value, sub, change, icon: Icon, attention, compact }, index) => {
        const cellBorder = print
          ? `border-b border-border ${index >= 3 ? "border-b-0" : ""} ${index % 3 !== 0 ? "border-l" : ""}`
          : `border-b border-border max-sm:odd:border-r max-sm:[&:nth-last-child(-n+2)]:border-b-0 sm:[&:not(:nth-child(3n+1))]:border-l sm:[&:nth-last-child(-n+3)]:border-b-0 xl:border-b-0 xl:[&:not(:first-child)]:border-l`;
        return (
          <div key={label} className={`min-w-0 px-4 py-4 sm:px-5 ${cellBorder}`}>
            <dt className="flex items-center gap-1.5 text-xs font-medium text-ink-muted">
              {Icon && <Icon size={14} className={attention ? "text-status-warning-text" : "text-brand-700"} aria-hidden="true" />}
              <span>{label}</span>
            </dt>
            <dd className={`mt-2 break-words font-bold leading-tight tabular-nums ${compact ? "text-base" : "text-xl"} ${attention ? "text-status-warning-text" : "text-ink"}`}>{value}</dd>
            <dd className="mt-1.5 text-[11px] leading-4 text-ink-subtle">{sub}</dd>
            {change && <dd className="mt-1 text-[11px] text-ink-muted">So tuần trước: {percentChange(change.change_pct)}</dd>}
          </div>
        );
      })}
    </dl>
  );
}

export function WeeklyChart({ report }) {
  const rows = report.days || [];
  const hasPartial = rows.some((row) => row.partial);
  const width = 760;
  const height = 230;
  const base = 166;
  const top = 24;
  const max = Math.max(1, ...rows.flatMap((row) => [row.pump_water_litres || 0, row.sensor_water_litres || 0]));
  const group = (width - 90) / 7;
  const ticks = [0, 0.5, 1];
  return (
    <figure>
      <figcaption className="mb-3 flex flex-wrap items-center justify-between gap-2 text-xs text-ink-muted">
        <span>Lít theo phần giao với từng ngày; số dưới trục là giờ bơm.{hasPartial ? " Dấu * là ngày chưa kết thúc." : ""}</span>
        <span className="flex flex-wrap gap-3">
          <span className="inline-flex items-center gap-1.5"><i className="inline-block h-2.5 w-2.5 rounded-xs bg-brand-700" />Lúc bơm chạy</span>
          <span className="inline-flex items-center gap-1.5"><i className="inline-block h-2.5 w-2.5 rounded-xs bg-accent-600" />Qua cảm biến</span>
        </span>
      </figcaption>
      <div className="overflow-x-auto">
        <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Nước tưới và giờ bơm theo ngày" className="h-auto w-full min-w-[620px] text-[11px] tabular-nums">
          {ticks.map((tick) => {
            const y = base - tick * (base - top);
            return <g key={tick}><line x1="48" x2={width - 14} y1={y} y2={y} stroke="#dbe5ea" strokeDasharray={tick ? "4 5" : undefined} /><text x="40" y={y + 4} textAnchor="end" fill="#52636d">{number(max * tick)} L</text></g>;
          })}
          {rows.map((row, index) => {
            const x = 56 + index * group + group / 2;
            const hasPump = Number.isFinite(row.pump_water_litres);
            const hasSensor = Number.isFinite(row.sensor_water_litres);
            const pumpHeight = hasPump ? (row.pump_water_litres / max) * (base - top) : 0;
            const sensorHeight = hasSensor ? (row.sensor_water_litres / max) * (base - top) : 0;
            const drawPumpHeight = hasPump && row.pump_water_litres === 0 ? 2 : pumpHeight;
            const drawSensorHeight = hasSensor && row.sensor_water_litres === 0 ? 2 : sensorHeight;
            return (
              <g key={row.day}>
                {hasPump && <rect x={x - 22} y={base - drawPumpHeight} width="18" height={drawPumpHeight} fill="#0f766e"><title>{row.day}: {litres(row.pump_water_litres)} lúc bơm chạy</title></rect>}
                {hasSensor && <rect x={x + 4} y={base - drawSensorHeight} width="18" height={drawSensorHeight} fill="#0284c7"><title>{row.day}: {litres(row.sensor_water_litres)} qua cảm biến</title></rect>}
                {!hasPump && !hasSensor && <text x={x} y={base - 8} textAnchor="middle" fill="#71828b">Thiếu dữ liệu</text>}
                <text x={x} y={base + 23} textAnchor="middle" fill="#263d46" fontWeight="600">{shortDay(row.day)}{row.partial ? "*" : ""}</text>
                <text x={x} y={base + 41} textAnchor="middle" fill="#647780">{Number.isFinite(row.total_duration_s) ? `${number(row.total_duration_s / 60, 1)} phút` : "—"}</text>
              </g>
            );
          })}
        </svg>
      </div>
    </figure>
  );
}

export function ZoneTable({ report, print = false, onSelectZone = null }) {
  const statsFailed = Boolean(report.data_quality?.source_errors?.daily_stats);
  const auditFailed = Boolean(report.data_quality?.source_errors?.audit);
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[760px] border-collapse text-left text-sm tabular-nums">
        <thead className="bg-surface-muted text-xs text-ink-muted">
          <tr>{["Zone", "Qua cảm biến", "Lúc bơm chạy", "Độ đầy đủ", "Đủ dữ liệu", "Chạy thực", "Điểm %/L"].map((label) => <th key={label} className="px-3 py-2.5 font-semibold">{label}</th>)}</tr>
        </thead>
        <tbody className="divide-y divide-border">
          {(report.zones || []).map((row) => (
            <tr key={`${row.greenhouse_id}/${row.zone_id}`} className="break-inside-avoid">
              <td className="px-3 py-3 font-semibold text-ink">
                {!print && onSelectZone ? (
                  <button
                    type="button"
                    onClick={() => onSelectZone(row.greenhouse_id, row.zone_id)}
                    className="rounded text-left text-brand-700 underline underline-offset-2 hover:text-brand-800"
                  >
                    {row.greenhouse_id} / {row.zone_id}
                  </button>
                ) : (
                  <span>{row.greenhouse_id} / {row.zone_id}</span>
                )}
              </td>
              <td className="px-3 py-3">
                {litres(row.sensor_water_litres)}
                <span className="block text-[11px] text-ink-subtle">{statsFailed ? "Nguồn thống kê lỗi" : `${number(row.measured_days, 0)}/7 ngày`}</span>
              </td>
              <td className="px-3 py-3">{litres(row.pump_water_litres)}</td>
              <td className="px-3 py-3">{coverage(row.data_completeness)}</td>
              <td className="px-3 py-3">{countPair(row.sufficient_runs, row.run_count)}</td>
              <td className="px-3 py-3">{duration(row.total_duration_s)}</td>
              <td className="px-3 py-3">{efficiency(row.efficiency_pp_per_litre, auditFailed ? "source_unavailable" : null)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {print && <p className="mt-2 text-xs text-ink-muted">Dấu — là không có mẫu hoặc chưa đủ cơ sở tính.</p>}
    </div>
  );
}

export function RankingTable({ report, print = false, onSelectGreenhouse = null }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[600px] border-collapse text-left text-sm tabular-nums">
        <thead className="border-y border-border text-xs text-ink-muted"><tr>{["Hạng", "Nhà kính", "Đưa vào tính", "Đủ dữ liệu", "Điểm %/L"].map((label) => <th key={label} className="px-3 py-2.5 font-semibold">{label}</th>)}</tr></thead>
        <tbody className="divide-y divide-border">
          {(report.ranking || []).map((row) => (
            <tr key={row.greenhouse_id}>
              <td className="px-3 py-3 font-bold text-brand-700">{row.rank || "—"}</td>
              <td className="px-3 py-3 font-semibold">
                {!print && onSelectGreenhouse ? (
                  <button
                    type="button"
                    onClick={() => onSelectGreenhouse(row.greenhouse_id)}
                    className="rounded text-left text-brand-700 underline underline-offset-2 hover:text-brand-800"
                  >
                    {row.greenhouse_id}
                  </button>
                ) : (
                  <span>{row.greenhouse_id}</span>
                )}
              </td>
              <td className="px-3 py-3">
                {countPair(row.eligible_runs, row.run_count)}
                <span className="text-xs text-ink-subtle">{ratioPercent(row.eligible_runs, row.run_count)}</span>
              </td>
              <td className="px-3 py-3">
                {countPair(row.sufficient_runs, row.run_count)}
                <span className="text-xs text-ink-subtle">{ratioPercent(row.sufficient_runs, row.run_count)}</span>
              </td>
              <td className="px-3 py-3 font-semibold">{efficiency(row.efficiency_pp_per_litre, row.status)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RunStatus({ run }) {
  const attention = inspectionLabel(run.inspection);
  return (
    <div className="space-y-1">
      <span className={`inline-flex rounded-full px-2 py-1 text-[11px] font-semibold ${attention ? "bg-status-warning-bg text-status-warning-text" : run.sufficient_data ? "bg-status-ok-bg text-status-ok-text" : "bg-surface-muted text-ink-muted"}`}>
        {runStateLabel(run)}
      </span>
      {!run.sufficient_data && run.exclusion_reasons?.length > 0 && <span className="block text-[11px] text-ink-subtle">{run.exclusion_reasons.length} lý do loại</span>}
    </div>
  );
}

function RunStartLabel({ run, timeZone }) {
  if (run.started_at) return formatDateTime(run.started_at, timeZone);
  if (run.first_seen_at) return <span>Chưa rõ mốc bật<span className="block text-[11px] text-ink-subtle">Thấy lúc {formatDateTime(run.first_seen_at, timeZone)}</span></span>;
  return "—";
}

export function RunsTable({ runs, onSelect, timeZone, print = false }) {
  return (
    <>
      <div className={`overflow-x-auto ${print ? "" : "hidden md:block"}`}>
        <table className="w-full min-w-[880px] border-collapse text-left text-sm tabular-nums">
          <thead className="bg-surface-muted text-xs text-ink-muted"><tr>{["Bắt đầu", "Zone", "Chạy thực", "Nước", "Ẩm trước → sau", "Chênh lệch", "Độ phủ", "Trạng thái", ...(!print ? ["Chi tiết"] : [])].map((label) => <th key={label} className="px-3 py-2.5 font-semibold">{label}</th>)}</tr></thead>
          <tbody className="divide-y divide-border">
            {(runs || []).map((run) => (
              <tr key={run.run_id} className="break-inside-avoid align-top">
                <td className="px-3 py-3"><RunStartLabel run={run} timeZone={timeZone} /></td>
                <td className="px-3 py-3 font-semibold">{run.greenhouse_id}/{run.zone_id}</td>
                <td className="px-3 py-3">{duration(run.actual_duration_s)}</td>
                <td className="px-3 py-3">{litres(run.water_litres)}</td>
                <td className="px-3 py-3">{moisture(run.before_moisture_pct)} → {moisture(run.after_moisture_pct)}</td>
                <td className={`whitespace-nowrap px-3 py-3 font-semibold ${run.moisture_delta_pp <= 0 && Number.isFinite(run.moisture_delta_pp) ? "text-status-warning-text" : ""}`}>{delta(run.moisture_delta_pp)}</td>
                <td className="px-3 py-3 text-xs">Lưu lượng {coverage(run.flow_coverage)}<br />Trước {coverage(run.before_coverage)} · Sau {coverage(run.after_coverage)}</td>
                <td className="px-3 py-3"><RunStatus run={run} /></td>
                {!print && <td className="px-3 py-3"><Button size="sm" variant="ghost" onClick={() => onSelect(run)}>Xem số đo</Button></td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!print && <div className="space-y-3 md:hidden">
        {(runs || []).map((run) => (
          <article key={run.run_id} className="border-b border-border pb-4 last:border-0">
            <div className="flex items-start justify-between gap-2"><div><p className="font-semibold">{run.greenhouse_id}/{run.zone_id}</p><p className="mt-1 text-xs text-ink-muted"><RunStartLabel run={run} timeZone={timeZone} /></p></div><RunStatus run={run} /></div>
            <dl className="mt-3 grid grid-cols-2 gap-3 text-xs"><div><dt className="text-ink-subtle">Nước / chạy</dt><dd className="mt-1 font-semibold">{litres(run.water_litres)} · {duration(run.actual_duration_s)}</dd></div><div><dt className="text-ink-subtle">Độ ẩm</dt><dd className="mt-1 font-semibold">{moisture(run.before_moisture_pct)} → {moisture(run.after_moisture_pct)} ({delta(run.moisture_delta_pp)})</dd></div></dl>
            <Button size="sm" variant="secondary" className="mt-3 w-full" onClick={() => onSelect(run)}>Xem số đo gốc</Button>
          </article>
        ))}
      </div>}
    </>
  );
}

export function ReportNotes({ report }) {
  const scopeNote = report.filters?.zone
    ? `Đang lọc riêng ${report.filters.gh}/${report.filters.zone}: bảng xếp hạng chỉ phản ánh dữ liệu của zone này.`
    : report.filters?.gh
      ? `Đang lọc riêng nhà kính ${report.filters.gh}. Chọn "Tất cả nhà kính" để so sánh xếp hạng giữa các nhà kính.`
      : null;
  return (
    <div className="space-y-2 text-xs leading-5 text-ink-muted">
      <p><strong className="text-ink">Tiêu chí demo:</strong> trung bình ẩm 5 phút trước bật và từ phút 5–10 sau tắt; độ phủ tối thiểu {number(report.criteria.min_coverage * 100, 0)}%; từ {number(report.criteria.ineffective_min_litres, 0)} L mà độ ẩm không tăng thì cần kiểm tra; nhà kính cần ít nhất {report.criteria.min_ranking_runs} lần đủ điều kiện để xếp hạng.</p>
      <p>Tổng nước qua cảm biến gồm cả nước khi bơm tắt. Nước và giờ chạy được chia theo ngày; số lần và chỉ số trước/sau gán cho ngày bắt đầu. Chỉ số hiệu quả dùng toàn bộ lần chạy đủ dữ liệu, không dựa trên trang đang hiển thị.</p>
      <p>Chỉ số phản ánh thay đổi quan sát được tại cảm biến. Diện tích luống, loại đất và vị trí cảm biến có thể khác nhau; đây là chỉ số mô tả vận hành, không phải kết luận năng suất hay lượng nước tiết kiệm.</p>
      {scopeNote && <p>{scopeNote}</p>}
      <p>Bản ghi thô lưu {report.data_quality.raw_retention_days} ngày. Khi hết hạn lưu, báo cáo giữ phần tổng hợp ngày còn có và đánh dấu phần chi tiết đã thiếu.</p>
    </div>
  );
}
