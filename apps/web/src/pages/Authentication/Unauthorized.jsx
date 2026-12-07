import React from "react";
import { ShieldAlert } from "lucide-react";
import { useNavigate } from "react-router-dom";
import BrandLogo from "../../components/ui/BrandLogo";
import Button from "../../components/ui/Button";

const Unauthorized = () => {
  const navigate = useNavigate();

  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-canvas px-4 py-8 text-ink">
      <div className="w-full max-w-md rounded-xl border border-border bg-surface p-8 text-center shadow-sm">
        <div className="mb-5 flex justify-center">
          <BrandLogo size={28} withWordmark className="text-base text-ink" />
        </div>
        <div className="mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-full bg-status-critical-bg text-status-critical-text">
          <ShieldAlert size={28} aria-hidden="true" />
        </div>
        <p className="text-sm font-bold text-status-critical-text tabular-nums">Lỗi 403</p>
        <h1 className="mt-1 text-2xl font-bold text-ink">Không có quyền truy cập</h1>
        <p className="mt-2 text-sm text-ink-muted">
          Bạn không có quyền truy cập trang này. Vui lòng liên hệ quản trị viên hoặc quay lại màn hình trước đó.
        </p>
        <div className="mt-6 flex flex-wrap justify-center gap-3">
          <Button type="button" onClick={() => navigate("/")}>
            Về trang chủ
          </Button>
          <Button type="button" variant="secondary" onClick={() => navigate(-1)}>
            Quay lại
          </Button>
        </div>
      </div>
    </div>
  );
};

export default Unauthorized;
