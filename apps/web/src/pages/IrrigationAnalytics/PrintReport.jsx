import React from "react";
import { createPortal } from "react-dom";
import { RankingTable, ReportNotes, RunsTable, SourceWarnings, SummaryMetrics, WeeklyChart, ZoneTable } from "./ReportBlocks";
import { buildPrintModel, formatDateTime, weekRangeLabel } from "../../utils/irrigationAnalyticsFormat";

export default function PrintReport({ report }) {
  if (!report) return null;
  const model = buildPrintModel(report);
  return createPortal(
    <article className="irrigation-print hidden" data-week-start={model.week_start} data-gh={model.filters.gh || "all"} data-zone={model.filters.zone || "all"}>
      <header className="border-b-2 border-brand-700 pb-3">
        <h1 className="text-2xl font-bold text-ink">{model.title}</h1>
        <p className="mt-2 text-sm">Tuần {weekRangeLabel(model)} · Múi giờ {model.timezone}</p>
        <p className="mt-1 text-sm">Bộ lọc: nhà kính {model.filters.gh || "tất cả"} · zone {model.filters.zone || "tất cả"}{model.provisional ? " · Số tạm" : ""}</p>
        <p className="mt-1 text-xs text-ink-muted">Tạo lúc {formatDateTime(model.generated_at, model.timezone)}</p>
      </header>
      <div className="mt-3"><SourceWarnings report={report} /></div>
      <section className="mt-4 overflow-hidden rounded-lg border border-border"><SummaryMetrics report={report} print /></section>
      <section className="mt-5 break-inside-avoid"><h2 className="mb-3 text-base font-bold">Diễn biến theo ngày</h2><WeeklyChart report={report} /></section>
      <section className="mt-5"><h2 className="mb-2 text-base font-bold">Bảng zone</h2><ZoneTable report={report} print /></section>
      <section className="mt-5 break-inside-avoid"><h2 className="mb-2 text-base font-bold">Xếp hạng nhà kính cùng kỳ</h2><RankingTable report={report} print /></section>
      <section className="mt-5"><h2 className="mb-2 text-base font-bold">Tất cả lần tưới theo bộ lọc ({model.runs.length})</h2><RunsTable runs={model.runs} timeZone={model.timezone} print /></section>
      <footer className="mt-5 border-t border-border pt-3"><ReportNotes report={report} /></footer>
    </article>,
    document.body,
  );
}
