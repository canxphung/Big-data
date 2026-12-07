// src/pages/Login/Login.jsx
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Eye, EyeOff } from "lucide-react";
import NotificationToast from "../../components/NotificationToast";
import BrandLogo from "../../components/ui/BrandLogo";
import Button from "../../components/ui/Button";
import { Field, Input } from "../../components/ui/Field";
import { ErrorState } from "../../components/ui/StateBlocks";
import { useAuth } from "../../contexts/authContextStore";

const Login = () => {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [notification, setNotification] = useState({ show: false, message: "", type: "error" });

  const { login, authError, setAuthError } = useAuth();

  useEffect(() => {
    setAuthError("");
  }, [setAuthError]);

  useEffect(() => {
    if (authError) {
      setNotification({
        show: true,
        message: authError,
        type: "error",
        onClose: () => setNotification((prev) => ({ ...prev, show: false })),
      });
    }
  }, [authError]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setIsLoading(true);
    setAuthError("");
    await login(email, password);
    setIsLoading(false);
  };

  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-canvas px-4 py-8 text-ink">
      <div className="w-full max-w-md rounded-xl border border-border bg-surface p-6 sm:p-8 shadow-sm">
        <div className="mb-6 flex flex-col items-center text-center">
          <BrandLogo size={36} withWordmark className="text-xl text-ink" />
          <h1 className="mt-4 text-2xl font-bold text-ink">Đăng nhập</h1>
          <p className="mt-1 text-sm text-ink-muted">
            Truy cập bảng điều khiển giám sát và vận hành tưới nhà kính.
          </p>
        </div>

        {authError && (
          <div className="mb-4">
            <ErrorState message={authError} />
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          <Field id="email" label="Email" required>
            <Input
              id="email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="ten@congty.vn"
              required
              autoComplete="email"
            />
          </Field>

          <Field id="password" label="Mật khẩu" required>
            <div className="relative">
              <Input
                id="password"
                type={showPassword ? "text" : "password"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Nhập mật khẩu"
                className="pr-10"
                required
                autoComplete="current-password"
              />
              <button
                type="button"
                className="absolute inset-y-0 right-0 flex items-center px-3 text-ink-subtle hover:text-ink"
                onClick={() => setShowPassword((prev) => !prev)}
                aria-label={showPassword ? "Ẩn mật khẩu" : "Hiện mật khẩu"}
              >
                {showPassword ? <Eye size={18} aria-hidden="true" /> : <EyeOff size={18} aria-hidden="true" />}
              </button>
            </div>
          </Field>

          <Button type="submit" size="lg" className="w-full" disabled={isLoading}>
            {isLoading ? (
              <>
                <span className="h-4 w-4 animate-spin rounded-full border-2 border-white border-t-transparent" aria-hidden="true" />
                <span>Đang đăng nhập...</span>
              </>
            ) : (
              "Đăng nhập"
            )}
          </Button>
        </form>

        <p className="mt-6 text-center text-sm text-ink-muted">
          Chưa có tài khoản?{" "}
          <Link to="/register" className="font-semibold text-accent-700 hover:underline">
            Đăng ký tài khoản
          </Link>
        </p>
      </div>

      {notification.show && notification.onClose && (
        <NotificationToast
          message={notification.message}
          type={notification.type}
          onClose={notification.onClose}
        />
      )}
    </div>
  );
};

export default Login;
