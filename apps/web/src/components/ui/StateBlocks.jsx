import React from "react";
import { AlertTriangle, Clock, Inbox, RefreshCw } from "lucide-react";
import Button from "./Button";

export const EmptyState = ({ icon = Inbox, title = "Chưa có dữ liệu", description = null, action = null }) => {
  const IconComponent = icon;
  return (
    <div className="rounded-xl border border-border bg-surface p-8 text-center">
      <IconComponent size={28} className="mx-auto text-ink-subtle" aria-hidden="true" />
      <p className="mt-2 text-sm font-semibold text-ink">{title}</p>
      {description && <p className="mt-1 text-xs text-ink-muted">{description}</p>}
      {action && <div className="mt-4 flex justify-center">{action}</div>}
    </div>
  );
};

export const ErrorState = ({ message, onRetry = null }) => (
  <div
    role="alert"
    className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-status-critical-border bg-status-critical-bg p-4 text-sm text-status-critical-text"
  >
    <div className="flex items-start gap-2.5">
      <AlertTriangle size={18} className="mt-0.5 shrink-0" aria-hidden="true" />
      <span>{message}</span>
    </div>
    {onRetry && (
      <Button type="button" variant="secondary" size="sm" onClick={onRetry}>
        <RefreshCw size={14} aria-hidden="true" />
        <span>Thử lại</span>
      </Button>
    )}
  </div>
);

export const StaleBanner = ({ message = "Đang hiển thị bản dữ liệu đã lưu gần nhất, chưa phải số đo mới nhất." }) => (
  <div
    role="status"
    className="flex items-start gap-2.5 rounded-xl border border-status-warning-border bg-status-warning-bg p-3.5 text-sm text-status-warning-text"
  >
    <Clock size={18} className="mt-0.5 shrink-0" aria-hidden="true" />
    <span>{message}</span>
  </div>
);
