import React from "react";

export const Skeleton = ({ className = "h-4 w-full" }) => (
  <div
    aria-hidden="true"
    className={`animate-pulse rounded-lg bg-surface-muted ${className}`}
  />
);

export default Skeleton;
