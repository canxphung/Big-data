import React from "react";
import { ShieldAlert } from "lucide-react";

const baseControlClass =
  "w-full rounded-lg border bg-surface px-3 py-2 text-sm text-ink placeholder:text-ink-subtle transition-colors disabled:cursor-not-allowed disabled:bg-surface-muted disabled:text-ink-subtle";

export const Input = ({ error = false, className = "", ...rest }) => (
  <input
    aria-invalid={error ? "true" : undefined}
    className={`${baseControlClass} ${error ? "border-status-critical" : "border-border-control"} ${className}`}
    {...rest}
  />
);

export const Select = ({ error = false, className = "", children, ...rest }) => (
  <select
    aria-invalid={error ? "true" : undefined}
    className={`${baseControlClass} ${error ? "border-status-critical" : "border-border-control"} ${className}`}
    {...rest}
  >
    {children}
  </select>
);

export const Textarea = ({ error = false, className = "", ...rest }) => (
  <textarea
    aria-invalid={error ? "true" : undefined}
    className={`${baseControlClass} ${error ? "border-status-critical" : "border-border-control"} ${className}`}
    {...rest}
  />
);

export const Field = ({ id, label, required = false, hint = null, error = null, className = "", children }) => (
  <div className={className}>
    {label && (
      <label htmlFor={id} className="mb-1 block text-xs font-semibold text-ink">
        {label}
        {required && <span className="ml-0.5 text-status-critical-text" aria-hidden="true">*</span>}
      </label>
    )}
    {children}
    {hint && !error && <p className="mt-1 text-xs text-ink-subtle">{hint}</p>}
    {error && (
      <p role="alert" className="mt-1 flex items-center gap-1 text-xs text-status-critical-text">
        <ShieldAlert size={13} className="shrink-0" aria-hidden="true" />
        <span>{error}</span>
      </p>
    )}
  </div>
);
