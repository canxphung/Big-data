import React from "react";

const TONES = {
  ghost: "text-ink-muted hover:bg-surface-muted hover:text-ink border-transparent",
  outline: "bg-surface text-ink border-border-control hover:bg-surface-muted",
  danger: "text-danger-700 hover:bg-danger-50 border-transparent",
};

const IconButton = ({
  type = "button",
  variant = "ghost",
  label,
  title,
  className = "",
  children,
  ...rest
}) => (
  <button
    type={type}
    aria-label={label}
    title={title || label}
    className={`inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${TONES[variant] || TONES.ghost} ${className}`}
    {...rest}
  >
    {children}
  </button>
);

export default IconButton;
