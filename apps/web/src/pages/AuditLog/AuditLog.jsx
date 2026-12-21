// src/pages/AuditLog/AuditLog.jsx
// Trang Nhật ký điều khiển bơm (/audit-log): chỉ đọc & xuất CSV, dành cho admin/manager.
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Download, Eye, FilterX, History, Lock, RefreshCw, Search } from "lucide-react";
import PageHeader from "../../components/PageHeader";
import Modal from "../../components/Modal";
import Button from "../../components/ui/Button";
import { Card } from "../../components/ui/Card";
import StatusBadge from "../../components/ui/StatusBadge";
import { EmptyState, ErrorState } from "../../components/ui/StateBlocks";
import { useAuth } from "../../contexts/authContextStore";
import { getZones } from "../../utils/bigdataService";
import {
  ACTION_OPTIONS,
  DEFAULT_TIMEZONE,
  SOURCE_OPTIONS,
  STATUS_OPTIONS,
  canViewAuditLog,
  exportAuditLogCsv,
  formatActionWithDuration,
  formatDurationVi,
  formatInTimezone,
  getAuditLog,
  parseBlobError,
  reasonLabel,
  runStatusLabel,
  sourceLabel,
  statusBadgeType,
  statusLabel,
  triggerCsvDownload,
} from "../../utils/auditLogService";

const EMPTY_FILTERS = {
  gh: "",
  zone: "",
  user_id: "",
  from: "",
  to: "",
  source: "",
  action: "",
  status: "",
};

const PAGE_LIMIT = 50;

function actorAccountLabel(item) {
  if (item.user_id) return item.user_id;
  if (item.source === "schedule" || item.source === "auto" || item.source === "system" || item.source === "local") {
    return "Hệ thống";
  }
  return "Không xác định";
}

function formatRunSummary(run) {
  if (!run) return "Không tạo lần tưới";
  if (run.status === "completed") return formatDurationVi(run.actual_duration_s);
  return runStatusLabel(run.status);
}

const AuditLog = () => {
  const { hasRole } = useAuth();
  const allowed = canViewAuditLog(hasRole);

  const [draftFilters, setDraftFilters] = useState(EMPTY_FILTERS);
  const [activeFilters, setActiveFilters] = useState(EMPTY_FILTERS);
  const [items, setItems] = useState([]);
  const [nextCursor, setNextCursor] = useState(null);
  const [timeZone, setTimeZone] = useState(DEFAULT_TIMEZONE);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState(null);
  const [exportError, setExportError] = useState(null);
  const [selected, setSelected] = useState(null);
  const [greenhouses, setGreenhouses] = useState([]);
  const abortRef = useRef(null);

  useEffect(() => {
    if (!allowed) return undefined;
    const ctrl = new AbortController();
    getZones(ctrl.signal)
      .then((res) => setGreenhouses(res?.greenhouses || []))
      .catch(() => setGreenhouses([]));
    return () => ctrl.abort();
  }, [allowed]);

  const zoneOptions = useMemo(() => {
    if (!draftFilters.gh) {
      return Array.from(new Set(greenhouses.flatMap((g) => (g.zones || []).map((z) => z.zone_id)))).sort();
    }
    const found = greenhouses.find((g) => g.greenhouse_id === draftFilters.gh);
    return (found?.zones || []).map((z) => z.zone_id);
  }, [greenhouses, draftFilters.gh]);

  const loadPage = useCallback(
    async (filters, { cursor = null, append = false } = {}) => {
      if (!allowed) return;
      if (!append) {
        abortRef.current?.abort();
        abortRef.current = new AbortController();
        setLoading(true);
        setError(null);
      } else {
        setLoadingMore(true);
      }
      try {
        const data = await getAuditLog(filters, {
          limit: PAGE_LIMIT,
          cursor,
          signal: abortRef.current?.signal,
        });
        setTimeZone(data?.timezone || DEFAULT_TIMEZONE);
        setNextCursor(data?.next_cursor || null);
        setItems((prev) => (append ? [...prev, ...(data?.items || [])] : data?.items || []));
      } catch (err) {
        if (err?.name === "CanceledError" || err?.code === "ERR_CANCELED") return;
        setError(err?.message || "Không thể tải nhật ký điều khiển.");
      } finally {
        setLoading(false);
        setLoadingMore(false);
      }
    },
    [allowed]
  );

  useEffect(() => {
    if (!allowed) return undefined;
    loadPage(activeFilters);
    return () => abortRef.current?.abort();
  }, [allowed, activeFilters, loadPage]);

  const handleApply = (e) => {
    e.preventDefault();
    setExportError(null);
    setActiveFilters({ ...draftFilters });
  };

  const handleReset = () => {
    setExportError(null);
    setDraftFilters(EMPTY_FILTERS);
    setActiveFilters(EMPTY_FILTERS);
  };

  const handleExportCsv = async () => {
    setExporting(true);
    setExportError(null);
    try {
      const blob = await exportAuditLogCsv(activeFilters);
      const stamp = new Date().toISOString().slice(0, 10);
      triggerCsvDownload(blob, `audit-log-${stamp}.csv`);
    } catch (err) {
      setExportError(await parseBlobError(err, "Không thể xuất CSV nhật ký điều khiển."));
    } finally {
      setExporting(false);
    }
  };

  if (!allowed) {
    return (
      <Card className="mx-auto max-w-xl text-center py-10">
        <Lock className="mx-auto mb-3 h-8 w-8 text-ink-subtle" aria-hidden="true" />
        <h1 className="text-lg font-bold text-ink">Không có quyền truy cập</h1>
        <p className="mt-1 text-sm text-ink-muted">
          Chỉ quản trị viên hoặc quản lý mới được xem và xuất nhật ký điều khiển bơm.
        </p>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Nhật ký điều khiển bơm"
        icon={History}
        description={`Theo dõi ai yêu cầu bật/tắt bơm, nguồn lệnh, phản hồi thiết bị và thời lượng chạy thực tế (${timeZone}).`}
        actions={(
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" onClick={() => loadPage(activeFilters)} disabled={loading}>
              <RefreshCw size={15} className={loading ? "animate-spin" : ""} aria-hidden="true" />
              <span>Làm mới</span>
            </Button>
            <Button variant="primary" onClick={handleExportCsv} disabled={exporting}>
              <Download size={15} aria-hidden="true" />
              <span>{exporting ? "Đang xuất..." : "Xuất CSV"}</span>
            </Button>
          </div>
        )}
      />

      <Card>
        <form onSubmit={handleApply} className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <label htmlFor="audit-gh" className="mb-1 block text-xs font-semibold text-ink-muted">Nhà kính</label>
              <input
                id="audit-gh"
                list="audit-gh-list"
                value={draftFilters.gh}
                onChange={(e) => setDraftFilters((prev) => ({ ...prev, gh: e.target.value, zone: "" }))}
                placeholder="VD: gh01"
                className="w-full rounded-lg border border-border-control bg-surface px-3 py-2 text-sm text-ink"
              />
              <datalist id="audit-gh-list">
                {greenhouses.map((g) => (
                  <option key={g.greenhouse_id} value={g.greenhouse_id} />
                ))}
              </datalist>
            </div>
            <div>
              <label htmlFor="audit-zone" className="mb-1 block text-xs font-semibold text-ink-muted">Zone</label>
              <input
                id="audit-zone"
                list="audit-zone-list"
                value={draftFilters.zone}
                onChange={(e) => setDraftFilters((prev) => ({ ...prev, zone: e.target.value }))}
                placeholder="VD: z2"
                className="w-full rounded-lg border border-border-control bg-surface px-3 py-2 text-sm text-ink"
              />
              <datalist id="audit-zone-list">
                {zoneOptions.map((z) => (
                  <option key={z} value={z} />
                ))}
              </datalist>
            </div>
            <div>
              <label htmlFor="audit-user" className="mb-1 block text-xs font-semibold text-ink-muted">Tài khoản (user_id)</label>
              <input
                id="audit-user"
                value={draftFilters.user_id}
                onChange={(e) => setDraftFilters((prev) => ({ ...prev, user_id: e.target.value }))}
                placeholder="ID tài khoản ổn định"
                className="w-full rounded-lg border border-border-control bg-surface px-3 py-2 text-sm text-ink"
              />
            </div>
            <div>
              <label htmlFor="audit-source" className="mb-1 block text-xs font-semibold text-ink-muted">Nguồn lệnh</label>
              <select
                id="audit-source"
                value={draftFilters.source}
                onChange={(e) => setDraftFilters((prev) => ({ ...prev, source: e.target.value }))}
                className="w-full rounded-lg border border-border-control bg-surface px-3 py-2 text-sm text-ink"
              >
                {SOURCE_OPTIONS.map((opt) => (
                  <option key={opt.value || "all"} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="audit-action" className="mb-1 block text-xs font-semibold text-ink-muted">Thao tác</label>
              <select
                id="audit-action"
                value={draftFilters.action}
                onChange={(e) => setDraftFilters((prev) => ({ ...prev, action: e.target.value }))}
                className="w-full rounded-lg border border-border-control bg-surface px-3 py-2 text-sm text-ink"
              >
                {ACTION_OPTIONS.map((opt) => (
                  <option key={opt.value || "all"} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="audit-status" className="mb-1 block text-xs font-semibold text-ink-muted">Trạng thái</label>
              <select
                id="audit-status"
                value={draftFilters.status}
                onChange={(e) => setDraftFilters((prev) => ({ ...prev, status: e.target.value }))}
                className="w-full rounded-lg border border-border-control bg-surface px-3 py-2 text-sm text-ink"
              >
                {STATUS_OPTIONS.map((opt) => (
                  <option key={opt.value || "all"} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="audit-from" className="mb-1 block text-xs font-semibold text-ink-muted">
                Từ ({timeZone})
              </label>
              <input
                id="audit-from"
                type="datetime-local"
                value={draftFilters.from}
                onChange={(e) => setDraftFilters((prev) => ({ ...prev, from: e.target.value }))}
                className="w-full rounded-lg border border-border-control bg-surface px-3 py-2 text-sm text-ink"
              />
            </div>
            <div>
              <label htmlFor="audit-to" className="mb-1 block text-xs font-semibold text-ink-muted">
                Đến ({timeZone})
              </label>
              <input
                id="audit-to"
                type="datetime-local"
                value={draftFilters.to}
                onChange={(e) => setDraftFilters((prev) => ({ ...prev, to: e.target.value }))}
                className="w-full rounded-lg border border-border-control bg-surface px-3 py-2 text-sm text-ink"
              />
            </div>
          </div>

          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <Button type="submit" variant="primary" disabled={loading}>
              <Search size={15} aria-hidden="true" />
              <span>Áp dụng lọc</span>
            </Button>
            <Button type="button" variant="secondary" onClick={handleReset} disabled={loading}>
              <FilterX size={15} aria-hidden="true" />
              <span>Xóa bộ lọc</span>
            </Button>
          </div>
        </form>
      </Card>

      {exportError && (
        <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">
          {exportError}
        </div>
      )}

      {error ? (
        <ErrorState message={error} onRetry={() => loadPage(activeFilters)} />
      ) : loading && items.length === 0 ? (
        <Card className="py-10 text-center text-sm text-ink-muted" role="status">
          Đang tải nhật ký điều khiển…
        </Card>
      ) : items.length === 0 ? (
        <EmptyState
          title="Chưa có bản ghi phù hợp"
          description="Không tìm thấy yêu cầu điều khiển bơm nào theo bộ lọc hiện tại. Chỉ lưu lịch sử từ thời điểm bật Audit Log."
        />
      ) : (
        <div className="space-y-4">
          {/* Desktop table */}
          <div className="hidden overflow-x-auto rounded-xl border border-border bg-surface md:block">
            <table className="w-full border-collapse text-left text-sm">
              <thead className="border-b border-border bg-surface-subtle text-xs font-semibold uppercase text-ink-subtle">
                <tr>
                  <th className="px-4 py-3">Giờ nhà kính</th>
                  <th className="px-4 py-3">Tài khoản</th>
                  <th className="px-4 py-3">Nguồn</th>
                  <th className="px-4 py-3">Zone</th>
                  <th className="px-4 py-3">Thao tác</th>
                  <th className="px-4 py-3">Kết quả</th>
                  <th className="px-4 py-3">Chạy thực tế</th>
                  <th className="px-4 py-3 text-right">Chi tiết</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {items.map((item) => (
                  <tr key={item.audit_id} className="hover:bg-surface-subtle/60">
                    <td className="whitespace-nowrap px-4 py-3 tabular-nums text-ink">
                      {formatInTimezone(item.requested_at, timeZone)}
                    </td>
                    <td className="px-4 py-3 font-medium text-ink">{actorAccountLabel(item)}</td>
                    <td className="px-4 py-3 text-ink-muted">{sourceLabel(item.source)}</td>
                    <td className="whitespace-nowrap px-4 py-3 font-mono text-xs text-ink">
                      {item.greenhouse_id}/{item.zone_id}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-ink">
                      {formatActionWithDuration(item.action, item.requested_duration_s)}
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex flex-col gap-1">
                        <StatusBadge status={statusBadgeType(item.status)} label={statusLabel(item.status)} />
                        {item.reason && (
                          <span className="text-xs text-ink-subtle">
                            {reasonLabel(item.reason, item.reason_detail)}
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-xs text-ink-muted">
                      {formatRunSummary(item.run)}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <Button variant="ghost" size="sm" onClick={() => setSelected(item)}>
                        <Eye size={14} aria-hidden="true" />
                        <span>Xem</span>
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Mobile cards */}
          <div className="space-y-3 md:hidden">
            {items.map((item) => (
              <Card key={item.audit_id} className="space-y-2.5 p-4">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <p className="font-mono text-xs font-semibold text-brand-700">
                      {item.greenhouse_id}/{item.zone_id}
                    </p>
                    <p className="text-xs tabular-nums text-ink-subtle">
                      {formatInTimezone(item.requested_at, timeZone)}
                    </p>
                  </div>
                  <StatusBadge status={statusBadgeType(item.status)} label={statusLabel(item.status)} />
                </div>
                <div className="grid grid-cols-2 gap-2 text-xs">
                  <div>
                    <span className="text-ink-subtle">Tài khoản:</span>{" "}
                    <span className="font-medium text-ink">{actorAccountLabel(item)}</span>
                  </div>
                  <div>
                    <span className="text-ink-subtle">Nguồn:</span>{" "}
                    <span className="text-ink">{sourceLabel(item.source)}</span>
                  </div>
                  <div>
                    <span className="text-ink-subtle">Thao tác:</span>{" "}
                    <span className="text-ink">{formatActionWithDuration(item.action, item.requested_duration_s)}</span>
                  </div>
                  <div>
                    <span className="text-ink-subtle">Thực tế:</span>{" "}
                    <span className="text-ink">{formatRunSummary(item.run)}</span>
                  </div>
                </div>
                {item.reason && (
                  <p className="text-xs text-ink-subtle">{reasonLabel(item.reason, item.reason_detail)}</p>
                )}
                <Button variant="secondary" size="sm" onClick={() => setSelected(item)} className="w-full">
                  <Eye size={14} aria-hidden="true" />
                  <span>Xem chi tiết</span>
                </Button>
              </Card>
            ))}
          </div>

          {nextCursor && (
            <div className="flex justify-center pt-2">
              <Button
                variant="secondary"
                disabled={loadingMore}
                onClick={() => loadPage(activeFilters, { cursor: nextCursor, append: true })}
              >
                {loadingMore ? "Đang tải thêm..." : "Tải thêm"}
              </Button>
            </div>
          )}
        </div>
      )}

      <Modal
        isOpen={Boolean(selected)}
        onClose={() => setSelected(null)}
        title="Chi tiết bản ghi điều khiển bơm"
      >
        {selected && (
          <div className="space-y-4 text-sm">
            <div className="grid grid-cols-1 gap-2 rounded-lg bg-surface-subtle p-3 sm:grid-cols-2">
              <div><span className="text-ink-subtle">Mã bản ghi:</span> <span className="font-mono text-xs break-all">{selected.audit_id}</span></div>
              <div><span className="text-ink-subtle">Mã lệnh:</span> <span className="font-mono text-xs break-all">{selected.command_id || "—"}</span></div>
              <div><span className="text-ink-subtle">Nhà kính/Zone:</span> <span className="font-mono">{selected.greenhouse_id}/{selected.zone_id}</span></div>
              <div><span className="text-ink-subtle">Nguồn / Actor:</span> {sourceLabel(selected.source)} ({selected.actor || "—"})</div>
              <div><span className="text-ink-subtle">Tài khoản:</span> {actorAccountLabel(selected)}</div>
              <div><span className="text-ink-subtle">Thao tác:</span> {formatActionWithDuration(selected.action, selected.requested_duration_s)}</div>
              <div><span className="text-ink-subtle">Nhận lệnh:</span> {formatInTimezone(selected.requested_at, timeZone)}</div>
              <div><span className="text-ink-subtle">Cập nhật:</span> {formatInTimezone(selected.updated_at, timeZone)}</div>
              <div><span className="text-ink-subtle">Phản hồi thiết bị:</span> {formatInTimezone(selected.result_event_time, timeZone)}</div>
              <div><span className="text-ink-subtle">Trạng thái:</span> {statusLabel(selected.status)}</div>
              {selected.blocking_command_id && (
                <div className="sm:col-span-2">
                  <span className="text-ink-subtle">Lệnh đang giữ quyền:</span>{" "}
                  <span className="font-mono text-xs break-all">{selected.blocking_command_id}</span>
                </div>
              )}
              {(selected.reason || selected.reason_detail) && (
                <div className="sm:col-span-2">
                  <span className="text-ink-subtle">Lý do:</span>{" "}
                  {selected.reason_detail || reasonLabel(selected.reason)}
                </div>
              )}
            </div>

            <div className="rounded-lg border border-border p-3">
              <h3 className="mb-2 text-xs font-semibold uppercase text-ink-subtle">Diễn biến lần bơm thực tế</h3>
              {!selected.run ? (
                <p className="text-xs text-ink-muted">Yêu cầu này không tạo lần tưới trên thiết bị.</p>
              ) : (
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  <div><span className="text-ink-subtle">Trạng thái:</span> {runStatusLabel(selected.run.status)}</div>
                  <div>
                    <span className="text-ink-subtle">Thời lượng thực tế:</span>{" "}
                    <span className="font-semibold text-ink">{formatDurationVi(selected.run.actual_duration_s)}</span>
                  </div>
                  <div>
                    <span className="text-ink-subtle">Thời lượng yêu cầu:</span>{" "}
                    {selected.run.requested_duration_s ? formatDurationVi(selected.run.requested_duration_s) : "—"}
                  </div>
                  <div>
                    <span className="text-ink-subtle">Lý do dừng:</span>{" "}
                    {selected.run.stop_reason ? reasonLabel(selected.run.stop_reason) : "—"}
                  </div>
                  <div>
                    <span className="text-ink-subtle">Bật lúc:</span>{" "}
                    {selected.run.started_at ? formatInTimezone(selected.run.started_at, timeZone) : "Chưa xác định"}
                  </div>
                  <div>
                    <span className="text-ink-subtle">Tắt lúc:</span>{" "}
                    {selected.run.stopped_at ? formatInTimezone(selected.run.stopped_at, timeZone) : "—"}
                  </div>
                  <div>
                    <span className="text-ink-subtle">Nguồn/Người bật:</span>{" "}
                    {sourceLabel(selected.run.start_source)}
                    {selected.run.start_user_id ? ` · ${selected.run.start_user_id}` : ""}
                  </div>
                  <div>
                    <span className="text-ink-subtle">Nguồn/Người tắt:</span>{" "}
                    {selected.run.stop_source ? sourceLabel(selected.run.stop_source) : "—"}
                    {selected.run.stop_user_id ? ` · ${selected.run.stop_user_id}` : ""}
                  </div>
                  <div><span className="text-ink-subtle">Lệnh bật:</span> <span className="font-mono text-xs break-all">{selected.run.start_command_id || "—"}</span></div>
                  <div><span className="text-ink-subtle">Lệnh tắt:</span> <span className="font-mono text-xs break-all">{selected.run.stop_command_id || "—"}</span></div>
                  {selected.run.boot_id && (
                    <div className="sm:col-span-2">
                      <span className="text-ink-subtle">Boot ID:</span>{" "}
                      <span className="font-mono text-xs break-all">{selected.run.boot_id}</span>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
};

export default AuditLog;
