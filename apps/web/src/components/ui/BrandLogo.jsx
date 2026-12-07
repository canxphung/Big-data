import React from "react";

/**
 * Logo chính thức SmartWater (Phác thảo 1: Giọt nước & gân lá).
 * Hỗ trợ variant="color" (nền sáng) và variant="mono" (currentColor).
 */
const BrandLogo = ({
  size = 28,
  variant = "color",
  withWordmark = false,
  className = "",
}) => {
  const primary = variant === "mono" ? "currentColor" : "#0f766e";
  const secondary = variant === "mono" ? "currentColor" : "#0369a1";

  const mark = (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      className="shrink-0"
      aria-hidden="true"
    >
      <path
        fill={primary}
        fillRule="evenodd"
        clipRule="evenodd"
        d="M16 2.5C22.2 10.2 25.5 15.2 25.5 20.5A9.5 9.5 0 0 1 6.5 20.5C6.5 15.2 9.8 10.2 16 2.5ZM16 9.5C12.7 13.4 10.7 16.9 10.7 20.5A5.3 5.3 0 0 0 21.3 20.5C21.3 16.9 19.3 13.4 16 9.5Z"
      />
      <path
        stroke={secondary}
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        d="M16 26.2V12.8M16 22.8L12.9 19.9M16 22.8L19.1 19.9M16 18.2L13.7 16.1M16 18.2L18.3 16.1"
      />
    </svg>
  );

  if (!withWordmark) {
    return <span className={`inline-flex items-center ${className}`}>{mark}</span>;
  }

  return (
    <span className={`inline-flex items-center gap-2 ${className}`}>
      {mark}
      <span className="font-bold tracking-tight text-current">SmartWater</span>
    </span>
  );
};

export default BrandLogo;
