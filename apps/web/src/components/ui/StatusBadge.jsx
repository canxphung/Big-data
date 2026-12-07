import React from "react";
import { sensorStatusPresentation } from "../../utils/sensorPresentation";

const StatusBadge = ({ status = "unknown", label: customLabel = null, className = "" }) => {
  const presentation = sensorStatusPresentation(status);
  const Icon = presentation.icon;
  return (
    <span
      className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-0.5 text-xs font-semibold ${presentation.chip} ${className}`}
    >
      <Icon size={13} className="shrink-0" aria-hidden="true" />
      <span>{customLabel || presentation.label}</span>
    </span>
  );
};

export default StatusBadge;
