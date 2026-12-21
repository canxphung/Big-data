import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CalendarDays, ChevronLeft, ChevronRight, Droplets, Lock, Printer, RefreshCw, RotateCcw, Search } from "lucide-react";
import PageHeader from "../../components/PageHeader";
import Modal from "../../components/Modal";
import Button from "../../components/ui/Button";
import { Card } from "../../components/ui/Card";
import { Select } from "../../components/ui/Field";
import { EmptyState, ErrorState } from "../../components/ui/StateBlocks";
import { useAuth } from "../../contexts/authContextStore";
import { errorMessage, getZones } from "../../utils/bigdataService";
import {
  canViewIrrigationAnalytics,
  coverage,
  currentMonday,
  delta,
  duration,
  exclusionLabel,
  formatDateTime,
  getIrrigationAnalyticsRuns,
  getWeeklyIrrigationAnalytics,
  inspectionLabel,
  litres,
  moisture,
  mondayOf,
  shiftDate,
  weekRangeLabel,
} from "../../utils/irrigationAnalyticsService";
import PrintReport from "./PrintReport";
import RunChart from "./RunChart";
import { RankingTable, ReportNotes, RunsTable, SourceWarnings, SummaryMetrics, WeeklyChart, ZoneTable } from "./ReportBlocks";

const PAGE_SIZE = 20;
const initialFilters = () => ({ week_start: currentMonday(), gh: "", zone: "" });

function isCanceled(err) {
  return err?.code === "ERR_CANCELED" || err?.name === "CanceledError";
}

function FilterForm({ draft, setDraft, active, onApply, onResetScope, loading, greenhouses }) {
  const zones = useMemo(() => greenhouses.find((item) => item.greenhouse_id === draft.gh)?.zones || [], [greenhouses, draft.gh]);
  const maxMonday = currentMonday();
  const isCurrentWeek = draft.week_start >= maxMonday;
  const hasScopeFilter = Boolean(active.gh || active.zone);
  const handleDateChange = (event) => {
    const snapped = mondayOf(event.target.value);
    if (!snapped) return;
    setDraft((old) => ({ ...old, week_start: snapped > maxMonday ? maxMonday : snapped }));
  };
  return (
    <form onSubmit={onApply}>
      <Card className="p-4 sm:p-5">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-[minmax(230px,1.3fr)_1fr_1fr_auto] lg:items-end">
          <div>
            <label htmlFor="irrigation-week" className="mb-1.5 block text-xs font-semibold text-ink-muted">Tuần bắt đầu thứ Hai</label>
            <div className="flex items-center gap-1.5">
              <Button type="button" variant="secondary" size="sm" aria-label="Tuần trước" onClick={() => setDraft((old) => ({ ...old, week_start: shiftDate(old.week_start, -7) }))}><ChevronLeft size={17} /></Button>
              <input id="irrigation-week" type="date" required max={maxMonday} value={draft.week_start} onChange={handleDateChange} className="min-w-0 flex-1 rounded-lg border border-border-control bg-surface px-3 py-2 text-sm tabular-nums" />
              <Button type="button" variant="secondary" size="sm" aria-label="Tuần sau" disabled={isCurrentWeek} onClick={() => setDraft((old) => ({ ...old, week_start: shiftDate(old.week_start, 7) }))}><ChevronRight size={17} /></Button>
            </div>
          </div>
          <div>
            <label htmlFor="irrigation-gh" className="mb-1.5 block text-xs font-semibold text-ink-muted">Nhà kính</label>
            <Select id="irrigation-gh" value={draft.gh} onChange={(event) => setDraft((old) => ({ ...old, gh: event.target.value, zone: "" }))}>
              <option value="">Tất cả nhà kính</option>
              {greenhouses.map((item) => <option key={item.greenhouse_id} value={item.greenhouse_id}>{item.greenhouse_id}</option>)}
            </Select>
          </div>
          <div>
            <label htmlFor="irrigation-zone" className="mb-1.5 block text-xs font-semibold text-ink-muted">Zone</label>
            <Select id="irrigation-zone" value={draft.zone} disabled={!draft.gh} onChange={(event) => setDraft((old) => ({ ...old, zone: event.target.value }))}>
              <option value="">Tất cả zone</option>
              {zones.map((item) => <option key={item.zone_id} value={item.zone_id}>{item.zone_id}</option>)}
            </Select>
          </div>
          <div className="flex flex-wrap gap-2">
            {hasScopeFilter && (
              <Button type="button" variant="secondary" onClick={onResetScope} disabled={loading}>
                <RotateCcw size={15} />
                Xem tất cả
              </Button>
            )}
            <Button type="submit" disabled={loading} className="flex-1 lg:flex-none"><Search size={15} />Xem báo cáo</Button>
          </div>
        </div>
        <p className="mt-3 text-xs text-ink-subtle">Tuần tính từ 00:00 thứ Hai theo múi giờ nhà kính; chọn ngày bất kỳ để tự chuyển về thứ Hai đầu tuần. Bấm nhà kính hoặc zone bên dưới để đi sâu vào từng lần tưới.</p>
      </Card>
    </form>
  );
}

function RunDetail({ run, timeZone }) {
  if (!run) return null;
  const inspection = inspectionLabel(run.inspection);
  return (
    <div className="space-y-5">
      {inspection && <div className="rounded-lg border border-status-warning-border bg-status-warning-bg px-4 py-3 text-sm font-semibold text-status-warning-text">{inspection}</div>}
      <dl className="grid grid-cols-1 gap-x-5 gap-y-3 rounded-lg bg-surface-subtle p-4 text-sm sm:grid-cols-2">
        <div>
          <dt className="text-xs text-ink-subtle">Bật bơm</dt>
          <dd className="mt-1 font-semibold tabular-nums">
            {run.started_at ? formatDateTime(run.started_at, timeZone) : run.first_seen_at ? `Chưa rõ mốc bật · thấy lúc ${formatDateTime(run.first_seen_at, timeZone)}` : "—"}
          </dd>
        </div>
        <div><dt className="text-xs text-ink-subtle">Tắt bơm</dt><dd className="mt-1 font-semibold tabular-nums">{formatDateTime(run.stopped_at, timeZone)}</dd></div>
        <div><dt className="text-xs text-ink-subtle">Chạy thực / nguồn bật</dt><dd className="mt-1 font-semibold">{duration(run.actual_duration_s)} · {run.start_source || "—"}</dd></div>
        <div><dt className="text-xs text-ink-subtle">Nước trong lần chạy</dt><dd className="mt-1 font-semibold">{litres(run.water_litres)} · phủ {coverage(run.flow_coverage)}</dd></div>
        <div><dt className="text-xs text-ink-subtle">Ẩm trước ({run.before_window ? `${formatDateTime(run.before_window.start, timeZone)} → ${formatDateTime(run.before_window.end, timeZone)}` : "—"})</dt><dd className="mt-1 font-semibold">{moisture(run.before_moisture_pct)} · phủ {coverage(run.before_coverage)}</dd></div>
        <div><dt className="text-xs text-ink-subtle">Ẩm sau ({run.after_window ? `${formatDateTime(run.after_window.start, timeZone)} → ${formatDateTime(run.after_window.end, timeZone)}` : "—"})</dt><dd className="mt-1 font-semibold">{moisture(run.after_moisture_pct)} · phủ {coverage(run.after_coverage)}</dd></div>
        <div className="sm:col-span-2"><dt className="text-xs text-ink-subtle">Chênh lệch</dt><dd className="mt-1 text-lg font-bold">{delta(run.moisture_delta_pp)}</dd></div>
      </dl>
      <RunChart run={run} timeZone={timeZone} />
      <div>
        <h3 className="text-sm font-semibold">Lý do đánh dấu</h3>
        {run.exclusion_reasons?.length ? <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-ink-muted">{run.exclusion_reasons.map((reason) => <li key={reason}>{exclusionLabel(reason)}{reason === "overlapping_irrigation" && run.interfering_run_ids?.length ? `: ${run.interfering_run_ids.join(", ")}` : ""}</li>)}</ul> : <p className="mt-2 text-sm text-ink-muted">Đủ dữ liệu theo tiêu chí demo. Không suy ra nguyên nhân vật lý từ nhãn kiểm tra.</p>}
      </div>
      <p className="break-all text-[11px] text-ink-subtle">Mã lần chạy: {run.run_id}</p>
    </div>
  );
}

export default function IrrigationAnalytics() {
  const { hasRole } = useAuth();
  const allowed = canViewIrrigationAnalytics(hasRole);
  const [draft, setDraft] = useState(initialFilters);
  const [active, setActive] = useState(initialFilters);
  const [greenhouses, setGreenhouses] = useState([]);
  const [report, setReport] = useState(null);
  const [runs, setRuns] = useState([]);
  const [nextCursor, setNextCursor] = useState(null);
  const [totalRuns, setTotalRuns] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [openingRunId, setOpeningRunId] = useState(null);
  const [error, setError] = useState(null);
  const [runsError, setRunsError] = useState(null);
  const [selected, setSelected] = useState(null);
  const abortRef = useRef(null);

  useEffect(() => {
    if (!allowed) return undefined;
    const controller = new AbortController();
    getZones(controller.signal).then((data) => setGreenhouses(data?.greenhouses || [])).catch(() => setGreenhouses([]));
    return () => controller.abort();
  }, [allowed]);

  const load = useCallback(async (filters) => {
    if (!allowed) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    setRunsError(null);
    setSelected(null);
    try {
      const weekly = await getWeeklyIrrigationAnalytics(filters, controller.signal);
      if (abortRef.current !== controller) return;
      setReport(weekly);
      try {
        const page = await getIrrigationAnalyticsRuns(filters, { limit: PAGE_SIZE, signal: controller.signal });
        if (abortRef.current !== controller) return;
        setRuns(page.items || []);
        setNextCursor(page.next_cursor || null);
        setTotalRuns(page.total || 0);
      } catch (runError) {
        if (isCanceled(runError) || abortRef.current !== controller) return;
        setRuns([]);
        setRunsError(errorMessage(runError));
      }
    } catch (loadError) {
      if (isCanceled(loadError) || abortRef.current !== controller) return;
      setReport(null);
      setError(errorMessage(loadError));
    } finally {
      if (abortRef.current === controller) setLoading(false);
    }
  }, [allowed]);

  useEffect(() => {
    load(active);
    return () => abortRef.current?.abort();
  }, [active, load]);

  const loadMore = async () => {
    if (!nextCursor) return;
    const controller = abortRef.current;
    setLoadingMore(true);
    setRunsError(null);
    try {
      const page = await getIrrigationAnalyticsRuns(active, { limit: PAGE_SIZE, cursor: nextCursor, signal: controller?.signal });
      if (abortRef.current !== controller) return;
      setRuns((old) => [...old, ...(page.items || [])]);
      setNextCursor(page.next_cursor || null);
      if (Number.isFinite(page.total)) setTotalRuns(page.total);
    } catch (loadError) {
      if (isCanceled(loadError) || abortRef.current !== controller) return;
      setRunsError(errorMessage(loadError));
    } finally {
      if (abortRef.current === controller) setLoadingMore(false);
    }
  };

  const openRunById = async (runId) => {
    const existing = runs.find((item) => item.run_id === runId);
    if (existing) {
      setSelected(existing);
      return;
    }
    if (!nextCursor) return;
    const controller = abortRef.current;
    setOpeningRunId(runId);
    setRunsError(null);
    try {
      let cursor = nextCursor;
      let loaded = [...runs];
      while (cursor) {
        const page = await getIrrigationAnalyticsRuns(active, { limit: PAGE_SIZE, cursor, signal: controller?.signal });
        if (abortRef.current !== controller) return;
        const pageItems = page.items || [];
        loaded = [...loaded, ...pageItems];
        cursor = page.next_cursor || null;
        setRuns(loaded);
        setNextCursor(cursor);
        if (Number.isFinite(page.total)) setTotalRuns(page.total);
        const match = pageItems.find((item) => item.run_id === runId);
        if (match) {
          setSelected(match);
          return;
        }
      }
    } catch (loadError) {
      if (isCanceled(loadError) || abortRef.current !== controller) return;
      setRunsError(errorMessage(loadError));
    } finally {
      if (abortRef.current === controller) setOpeningRunId(null);
    }
  };

  const apply = (event) => {
    event.preventDefault();
    setActive({ ...draft });
  };

  const drillDown = (gh, zone = "") => {
    const next = { week_start: active.week_start, gh, zone };
    setDraft(next);
    setActive(next);
  };

  const resetScope = () => {
    drillDown("", "");
  };

  if (!allowed) {
    return <Card className="mx-auto max-w-xl py-10 text-center"><Lock className="mx-auto mb-3 h-8 w-8 text-ink-subtle" /><h1 className="text-lg font-bold">Không có quyền truy cập</h1><p className="mt-2 text-sm text-ink-muted">Chỉ quản trị viên hoặc quản lý mới được xem dữ liệu lần chạy bơm và phân tích hiệu quả tưới.</p></Card>;
  }

  const attention = report?.runs?.filter((run) => run.inspection) || [];
  return (
    <div className="space-y-6" data-testid="irrigation-analytics-page">
      <PageHeader
        title="Hiệu quả tưới"
        icon={Droplets}
        description={report ? `Sổ tuần ${weekRangeLabel(report)} · ${report.timezone}` : "Đối chiếu nước tưới, giờ bơm và phản hồi độ ẩm tại cảm biến."}
        meta={report?.provisional ? "Số tạm · so với cùng khoảng đã trôi qua của tuần trước" : report ? "Báo cáo tuần hoàn chỉnh" : null}
        actions={<div className="flex flex-wrap gap-2"><Button variant="secondary" onClick={() => load(active)} disabled={loading}><RefreshCw size={15} className={loading ? "animate-spin" : ""} />Làm mới</Button><Button onClick={() => window.print()} disabled={!report || loading}><Printer size={15} />In / Lưu PDF</Button></div>}
      />
      <FilterForm draft={draft} setDraft={setDraft} active={active} onApply={apply} onResetScope={resetScope} loading={loading} greenhouses={greenhouses} />
      {error ? <ErrorState message={error} onRetry={() => load(active)} /> : loading && !report ? <Card role="status" className="py-14 text-center text-sm text-ink-muted"><span className="mx-auto mb-3 block h-8 w-8 animate-spin rounded-full border-2 border-border border-t-brand-700" />Đang ghép lần chạy bơm với các cửa sổ số đo…</Card> : report && (
        <>
          <SourceWarnings report={report} />
          <section aria-label="Tổng quan tuần" className="overflow-hidden rounded-xl border border-border bg-surface"><SummaryMetrics report={report} /></section>
          <section className="rounded-xl border border-border bg-surface p-4 sm:p-5" aria-labelledby="irrigation-daily-chart"><div className="mb-4 flex items-start justify-between gap-3"><div><h2 id="irrigation-daily-chart" className="text-lg font-bold">Nước và giờ bơm theo ngày</h2><p className="mt-1 text-xs text-ink-muted">Cột để trống khi không có mẫu; lần chạy qua nửa đêm được chia đúng phần giao.</p></div><CalendarDays className="shrink-0 text-brand-700" /></div><WeeklyChart report={report} /></section>
          <section className="min-w-0 rounded-xl border border-border bg-surface p-4 sm:p-5" aria-labelledby="irrigation-zone-table"><h2 id="irrigation-zone-table" className="text-lg font-bold">Mỗi zone dùng bao nhiêu nước?</h2><p className="mb-4 mt-1 text-xs text-ink-muted">Độ đầy đủ lấy từ thống kê ngày B1; tổng chỉ cộng ngày có mẫu.</p><ZoneTable report={report} onSelectZone={drillDown} /></section>
          <section className="min-w-0 rounded-xl border border-border bg-surface p-4 sm:p-5" aria-labelledby="irrigation-ranking"><h2 id="irrigation-ranking" className="text-lg font-bold">Nhà kính nào tăng ẩm trên lít cao hơn?</h2><p className="mb-4 mt-1 text-xs text-ink-muted">Chỉ xếp hạng từ {report.criteria.min_ranking_runs} lần đủ điều kiện, cùng kỳ.</p><RankingTable report={report} onSelectGreenhouse={(gh) => drillDown(gh, "")} /></section>
          <section className="rounded-xl border border-border bg-surface p-4 sm:p-5" aria-labelledby="irrigation-runs">
            <div className="mb-4"><h2 id="irrigation-runs" className="text-lg font-bold">Từng lần tưới</h2><p className="mt-1 text-xs text-ink-muted">Đang tải {runs.length}/{totalRuns || report.runs.length} lần. Xếp hạng và tổng tuần luôn tính trên toàn bộ dữ liệu.</p></div>
            {attention.length > 0 && (
              <div className="mb-5 rounded-lg border border-status-warning-border bg-status-warning-bg p-3">
                <h3 className="text-sm font-semibold text-status-warning-text">Cần kiểm tra trong tuần ({attention.length})</h3>
                <ul className="mt-2 space-y-1 text-xs text-ink-muted">
                  {attention.slice(0, 5).map((run) => (
                    <li key={run.run_id}>
                      <button
                        type="button"
                        disabled={openingRunId === run.run_id}
                        onClick={() => openRunById(run.run_id)}
                        className="rounded text-left underline underline-offset-2 hover:text-ink disabled:opacity-60"
                      >
                        <strong>{run.greenhouse_id}/{run.zone_id}</strong> · {formatDateTime(run.started_at, report.timezone)} · {inspectionLabel(run.inspection)}
                      </button>
                    </li>
                  ))}
                  {attention.length > 5 && <li>Và {attention.length - 5} lần khác trong danh sách.</li>}
                </ul>
              </div>
            )}
            {runsError && <div className="mb-4"><ErrorState message={runsError} onRetry={() => load(active)} /></div>}
            {!runs.length && !runsError ? (
              <EmptyState
                title={report.data_quality?.source_errors?.audit ? "Không đọc được danh sách lần tưới" : "Chưa có lần tưới phù hợp"}
                description={report.data_quality?.source_errors?.audit ? "Nguồn Redis/Audit Log đang lỗi nên chưa thể ghép các lần chạy bơm. Số liệu thống kê ngày phía trên vẫn giữ nguyên." : "Thử tuần hoặc bộ lọc khác. Lần tưới chỉ xuất hiện sau khi Audit Log ghi nhận chuyển trạng thái bơm từ thiết bị."}
              />
            ) : <RunsTable runs={runs} onSelect={setSelected} timeZone={report.timezone} />}
            {nextCursor && <div className="mt-5 text-center"><Button variant="secondary" onClick={loadMore} disabled={loadingMore}>{loadingMore ? "Đang tải thêm…" : "Tải thêm lần tưới"}</Button></div>}
          </section>
          <section className="rounded-xl border border-border bg-surface-subtle p-4 sm:p-5" aria-label="Tiêu chí và giới hạn dữ liệu"><ReportNotes report={report} /></section>
        </>
      )}
      <Modal isOpen={Boolean(selected)} onClose={() => setSelected(null)} title={selected ? `${selected.greenhouse_id}/${selected.zone_id} · Số đo lần tưới` : "Số đo lần tưới"} panelClassName="max-w-4xl"><RunDetail run={selected} timeZone={report?.timezone} /></Modal>
      <PrintReport report={report} />
    </div>
  );
}
