import test from "node:test";
import assert from "node:assert/strict";
import {
  buildAuditQueryParams,
  canViewAuditLog,
  formatActionWithDuration,
  formatDurationVi,
  formatInTimezone,
  localDateTimeToUtcIso,
  reasonLabel,
  sourceLabel,
  statusLabel,
} from "../src/utils/auditLogFormat.js";

test("formats 2m9s duration and action labels matching acceptance example", () => {
  assert.equal(formatDurationVi(129), "2 phút 9 giây");
  assert.equal(formatDurationVi(300), "5 phút");
  assert.equal(formatDurationVi(60), "1 phút");
  assert.equal(formatDurationVi(null), "Chưa xác định");
  assert.equal(formatActionWithDuration("on", 300), "Bật 5 phút");
  assert.equal(formatActionWithDuration("off", null), "Tắt");
  assert.equal(sourceLabel("telegram"), "Telegram");
  assert.equal(sourceLabel("web"), "Web");
  assert.equal(sourceLabel("schedule"), "Lịch tưới");
  assert.equal(statusLabel("applied"), "Đã thực hiện");
  assert.match(reasonLabel("control_held"), /ưu tiên cao hơn/);
});

test("converts greenhouse local time inputs to UTC across midnight", () => {
  assert.equal(localDateTimeToUtcIso("2026-12-21T00:30"), "2026-12-20T17:30:00.000Z");
  const formatted = formatInTimezone("2026-12-21T01:00:00.000Z", "Asia/Ho_Chi_Minh");
  assert.match(formatted, /08:00:00/);
});

test("builds consistent query params for list and CSV export", () => {
  const filters = {
    gh: "gh01",
    zone: "z2",
    user_id: "u01",
    source: "telegram",
    action: "on",
    status: "applied",
    from: "2026-12-21T08:00",
    to: "2026-12-21T09:00",
  };
  const listParams = buildAuditQueryParams(filters, { limit: 50, cursor: "abc", includePaging: true });
  assert.equal(listParams.limit, 50);
  assert.equal(listParams.cursor, "abc");
  assert.equal(listParams.from, "2026-12-21T01:00:00.000Z");

  const exportParams = buildAuditQueryParams(filters, { includePaging: false });
  assert.equal("limit" in exportParams, false);
  assert.equal("cursor" in exportParams, false);
  assert.equal(exportParams.to, "2026-12-21T02:00:00.000Z");
});

test("restricts audit log access to admin and manager", () => {
  assert.equal(canViewAuditLog((r) => r === "admin"), true);
  assert.equal(canViewAuditLog((r) => r === "manager"), true);
  assert.equal(canViewAuditLog((r) => r === "user"), false);
  assert.equal(canViewAuditLog((r) => r === "customer"), false);
  assert.equal(canViewAuditLog(null), false);
});
