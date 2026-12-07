import React from "react";

export const Card = ({ className = "", children, ...rest }) => (
  <div
    className={`rounded-xl border border-border bg-surface p-4 sm:p-5 ${className}`}
    {...rest}
  >
    {children}
  </div>
);

export const StatCard = ({
  label,
  value,
  sub = null,
  icon = null,
  toneClass = "text-ink",
  className = "",
}) => {
  const IconComponent = icon;
  return (
    <div className={`rounded-xl border border-border bg-surface p-4 ${className}`}>
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs font-semibold text-ink-muted">{label}</p>
        {IconComponent && <IconComponent size={16} className="shrink-0 text-ink-subtle" aria-hidden="true" />}
      </div>
      <p className={`mt-1.5 text-2xl font-bold tabular-nums ${toneClass}`}>{value}</p>
      {sub && <p className="mt-1 text-xs text-ink-subtle">{sub}</p>}
    </div>
  );
};
