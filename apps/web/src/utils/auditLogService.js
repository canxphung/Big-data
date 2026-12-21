// src/utils/auditLogService.js
// Gọi API Nhật ký điều khiển bơm qua gateway (/api/v1/core-operations/audit-log).
import api from "./api";
import { buildAuditQueryParams } from "./auditLogFormat";

export * from "./auditLogFormat";

export const AUDIT_LOG_ENDPOINT = "/core-operations/audit-log";
export const AUDIT_LOG_EXPORT_ENDPOINT = "/core-operations/audit-log/export";

export async function getAuditLog(filters = {}, { limit = 50, cursor = null, signal } = {}) {
  const params = buildAuditQueryParams(filters, { limit, cursor, includePaging: true });
  const { data } = await api.get(AUDIT_LOG_ENDPOINT, { params, signal });
  return data;
}

export async function exportAuditLogCsv(filters = {}, { signal } = {}) {
  const params = buildAuditQueryParams(filters, { includePaging: false });
  const response = await api.get(AUDIT_LOG_EXPORT_ENDPOINT, {
    params,
    signal,
    responseType: "blob",
  });
  return response.data;
}

export async function parseBlobError(error, fallback = "Không thể xuất CSV.") {
  const blob = error?.originalError;
  if (typeof Blob !== "undefined" && blob instanceof Blob) {
    try {
      const text = await blob.text();
      const parsed = JSON.parse(text);
      if (parsed?.detail) return String(parsed.detail);
      if (parsed?.message) return String(parsed.message);
    } catch {
      // Giữ thông điệp mặc định khi blob không phải JSON.
    }
  }
  return error?.message || fallback;
}

export function triggerCsvDownload(blob, filename = "audit-log.csv") {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
