import React from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { isRouteErrorResponse, useRouteError } from "react-router-dom";
import BrandLogo from "../components/ui/BrandLogo";
import Button from "../components/ui/Button";
import { isChunkLoadError } from "../utils/staleChunk";

// errorElement của cây route: thay trang lỗi mặc định của React Router.
// Nằm ngoài AuthProvider nên không được dùng useAuth.
const RouteError = () => {
  const error = useRouteError();
  const stale = isChunkLoadError(error);
  const detail = isRouteErrorResponse(error)
    ? `${error.status} ${error.statusText}`.trim()
    : error?.message;

  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-canvas px-4 py-8 text-ink">
      <div className="w-full max-w-md rounded-xl border border-border bg-surface p-8 text-center shadow-sm">
        <div className="mb-5 flex justify-center">
          <BrandLogo size={28} withWordmark className="text-base text-ink" />
        </div>
        <div className="mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-full bg-surface-muted text-accent-700">
          {stale ? <RefreshCw size={28} aria-hidden="true" /> : <AlertTriangle size={28} aria-hidden="true" />}
        </div>
        <h1 className="text-2xl font-bold text-ink">
          {stale ? "Ứng dụng vừa được cập nhật" : "Đã xảy ra lỗi"}
        </h1>
        <p className="mt-2 text-sm text-ink-muted">
          {stale
            ? "Trang đang mở là bản cũ. Tải lại trang để dùng phiên bản mới."
            : "Trang không hiển thị được. Thử tải lại, nếu vẫn lỗi hãy về trang chủ."}
        </p>
        {!stale && detail ? (
          <p className="mt-3 break-words rounded-lg bg-surface-muted px-3 py-2 text-left font-mono text-xs text-ink-muted">
            {detail}
          </p>
        ) : null}
        <div className="mt-6 flex flex-wrap justify-center gap-3">
          <Button type="button" onClick={() => window.location.reload()}>
            Tải lại trang
          </Button>
          <Button type="button" variant="secondary" onClick={() => window.location.assign("/")}>
            Về trang chủ
          </Button>
        </div>
      </div>
    </div>
  );
};

export default RouteError;
