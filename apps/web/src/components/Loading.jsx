import React from "react";

const Loading = () => {
  return (
    <div className="flex h-screen flex-col items-center justify-center bg-canvas px-4">
      <div className="h-10 w-10 animate-spin rounded-full border-2 border-border border-t-brand-700" aria-hidden="true" />
      <p className="mt-4 text-sm font-medium text-ink-muted">
        Đang tải dữ liệu, vui lòng chờ trong giây lát...
      </p>
    </div>
  );
};

export default Loading;
