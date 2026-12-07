import React from "react";

const Tabs = ({ tabs = [], value, onChange, ariaLabel = "Thẻ điều hướng", className = "" }) => (
  <div
    role="tablist"
    aria-label={ariaLabel}
    className={`inline-flex max-w-full overflow-x-auto border-b border-border ${className}`}
  >
    {tabs.map((tab) => {
      const selected = tab.value === value;
      return (
        <button
          key={tab.value}
          type="button"
          role="tab"
          aria-selected={selected}
          onClick={() => onChange(tab.value)}
          className={`whitespace-nowrap border-b-2 px-3 py-2 text-xs font-semibold transition-colors ${
            selected
              ? "border-brand-700 text-brand-700"
              : "border-transparent text-ink-subtle hover:text-ink"
          }`}
        >
          {tab.label}
        </button>
      );
    })}
  </div>
);

export default Tabs;
