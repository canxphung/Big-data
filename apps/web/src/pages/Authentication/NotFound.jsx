import React from "react";
import { Compass } from "lucide-react";
import { useNavigate } from "react-router-dom";
import BrandLogo from "../../components/ui/BrandLogo";
import Button from "../../components/ui/Button";

const NotFound = () => {
  const navigate = useNavigate();

  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-canvas px-4 py-8 text-ink">
      <div className="w-full max-w-md rounded-xl border border-border bg-surface p-8 text-center shadow-sm">
        <div className="mb-5 flex justify-center">
          <BrandLogo size={28} withWordmark className="text-base text-ink" />
        </div>
        <div className="mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-full bg-surface-muted text-accent-700">
          <Compass size={28} aria-hidden="true" />
        </div>
        <p className="text-sm font-bold text-accent-700 tabular-nums">Lỗi 404</p>
        <h1 className="mt-1 text-2xl font-bold text-ink">Không tìm thấy trang</h1>
        <p className="mt-2 text-sm text-ink-muted">
          Trang bạn đang tìm không tồn tại hoặc đường dẫn đã được chuyển.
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

export default NotFound;
