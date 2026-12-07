import React from "react";

const PageHeader = ({
  title,
  description,
  meta = null,
  icon = null,
  iconClassName = "text-brand-700",
  actions = null,
}) => {
  const IconComponent = icon;
  return (
    <div className="mb-6 flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
      <div className="min-w-0">
        <h1 className="flex items-center gap-2.5 text-2xl font-bold text-ink sm:text-3xl">
          {IconComponent && <IconComponent size={26} className={`shrink-0 ${iconClassName}`} aria-hidden="true" />}
          <span className="break-words">{title}</span>
        </h1>
        {description && (
          <p className="mt-1 text-sm text-ink-muted">{description}</p>
        )}
        {meta && (
          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs sm:text-sm text-ink-subtle">
            {meta}
          </div>
        )}
      </div>
      {actions && (
        <div className="flex shrink-0 flex-wrap items-end gap-2">
          {actions}
        </div>
      )}
    </div>
  );
};

export default PageHeader;
