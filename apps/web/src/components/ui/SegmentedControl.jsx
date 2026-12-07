import React from "react";

const SegmentedControl = ({
  options = [],
  value,
  onChange,
  ariaLabel = "Chọn giá trị",
  className = "",
}) => (
  <div
    role="group"
    aria-label={ariaLabel}
    className={`inline-flex rounded-lg border border-border bg-surface-muted p-0.5 ${className}`}
  >
    {options.map((option) => {
      const selected = option.value === value;
      return (
        <button
          key={option.value}
          type="button"
          aria-pressed={selected}
          onClick={() => onChange(option.value)}
          className={`whitespace-nowrap rounded-md px-2.5 py-1 text-xs font-semibold transition-colors ${
            selected
              ? "bg-brand-700 text-white"
              : "text-ink-muted hover:text-ink"
          }`}
        >
          {option.label}
        </button>
      );
    })}
  </div>
);

export default SegmentedControl;
