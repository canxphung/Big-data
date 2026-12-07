import React from "react";

const PageHeader = ({
  title,
  description,
  meta = null,
  icon: Icon = null,
  iconClassName = "text-brand-600",
  actions = null,
}) => (
  <div className="mb-6 flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
    <div className="min-w-0">
      <h1 className="flex items-center gap-2.5 text-2xl sm:text-3xl font-bold text-ink">
        {Icon && <Icon size={28} className={`shrink-0 ${iconClassName}`} aria-hidden="true" />}
        <span className="break-words">{title}</span>
      </h1>
      {description && (
        <p className="mt-1 text-sm text-ink-muted">{description}</p>
      )}
      {meta && (
        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-sm text-ink-subtle">
          {meta}
        </div>
      )}
    </div>
    {actions && (
      <div className="flex flex-wrap items-end gap-2 shrink-0">
        {actions}
      </div>
    )}
  </div>
);

export default PageHeader;
