// src/pages/SignUp/SignUp.jsx
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Eye, EyeOff } from "lucide-react";
import NotificationToast from "../../components/NotificationToast";
import BrandLogo from "../../components/ui/BrandLogo";
import Button from "../../components/ui/Button";
import { Field, Input } from "../../components/ui/Field";
import { ErrorState } from "../../components/ui/StateBlocks";
import { useAuth } from "../../contexts/authContextStore";

const SignUp = () => {
  const [formData, setFormData] = useState({
    firstName: "",
    lastName: "",
    birth: "",
    address: "",
    email: "",
    phone: "",
    username: "",
    password: "",
  });
  const [showPassword, setShowPassword] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [formError, setFormError] = useState("");
  const [notification, setNotification] = useState({ show: false, message: "", type: "success" });

  const { register, authError, setAuthError } = useAuth();
  const navigate = useNavigate();

  useEffect(() => {
    setAuthError("");
  }, [setAuthError]);

  const showToast = (message, type = "info") => {
    setNotification({
      show: true,
      message,
      type,
      onClose: () => setNotification((prev) => ({ ...prev, show: false })),
    });
  };

  useEffect(() => {
    if (authError) {
      setFormError(authError);
      showToast(authError, "error");
    }
  }, [authError]);

  const handleChange = (e) => {
    setFormData((prev) => ({ ...prev, [e.target.name]: e.target.value }));
  };

  const validateForm = () => {
    const { firstName, lastName, email, password, phone, username } = formData;
    if (!firstName || !lastName || !email || !password || !username) {
      const msg = "Vui lòng điền các trường Họ, Tên, Tên đăng nhập, Email và Mật khẩu.";
      setFormError(msg);
      showToast(msg, "error");
      return false;
    }
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      const msg = "Địa chỉ email không hợp lệ.";
      setFormError(msg);
      showToast(msg, "error");
      return false;
    }
    if (password.length < 6 || !/\d/.test(password) || !/[a-zA-Z]/.test(password)) {
      const msg = "Mật khẩu phải có ít nhất 6 ký tự, bao gồm cả chữ cái và số.";
      setFormError(msg);
      showToast(msg, "error");
      return false;
    }
    if (phone && !/^[0-9]{10,11}$/.test(phone)) {
      const msg = "Số điện thoại không hợp lệ (10–11 chữ số).";
      setFormError(msg);
      showToast(msg, "error");
      return false;
    }
    return true;
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setAuthError("");
    setFormError("");
    if (!validateForm()) return;

    setIsLoading(true);
    try {
      const result = await register({
        firstName: formData.firstName,
        lastName: formData.lastName,
        email: formData.email,
        password: formData.password,
      });

      if (result.success) {
        showToast(result.message || "Đăng ký thành công! Vui lòng đăng nhập.", "success");
        setTimeout(() => {
          navigate("/login");
        }, 1500);
      }
    } catch {
      const msg = "Đăng ký thất bại do lỗi hệ thống. Vui lòng thử lại sau.";
      setFormError(msg);
      showToast(msg, "error");
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-canvas px-4 py-8 text-ink">
      <div className="w-full max-w-xl rounded-xl border border-border bg-surface p-6 sm:p-8 shadow-sm">
        <div className="mb-6 flex flex-col items-center text-center sm:items-start sm:text-left">
          <BrandLogo size={32} withWordmark className="text-lg text-ink" />
          <h1 className="mt-4 text-2xl font-bold text-ink">Đăng ký tài khoản</h1>
          <p className="mt-1 text-sm text-ink-muted">
            Điền thông tin để tạo tài khoản truy cập hệ thống SmartWater. Trường (*) là bắt buộc.
          </p>
        </div>

        {formError && (
          <div className="mb-4">
            <ErrorState message={formError} />
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Field id="firstName" label="Họ" required>
              <Input
                id="firstName"
                name="firstName"
                value={formData.firstName}
                onChange={handleChange}
                placeholder="Nguyễn"
                required
              />
            </Field>
            <Field id="lastName" label="Tên" required>
              <Input
                id="lastName"
                name="lastName"
                value={formData.lastName}
                onChange={handleChange}
                placeholder="Văn A"
                required
              />
            </Field>
            <Field id="username" label="Tên đăng nhập" required>
              <Input
                id="username"
                name="username"
                value={formData.username}
                onChange={handleChange}
                placeholder="nguyenvana"
                required
              />
            </Field>
            <Field id="birth" label="Ngày sinh">
              <Input
                id="birth"
                name="birth"
                type="date"
                value={formData.birth}
                onChange={handleChange}
              />
            </Field>
            <Field id="email" label="Email" required>
              <Input
                id="email"
                name="email"
                type="email"
                value={formData.email}
                onChange={handleChange}
                placeholder="example@email.com"
                autoComplete="email"
                required
              />
            </Field>
            <Field id="phone" label="Số điện thoại">
              <Input
                id="phone"
                name="phone"
                type="tel"
                value={formData.phone}
                onChange={handleChange}
                placeholder="0912345678"
              />
            </Field>
            <Field id="address" label="Địa chỉ" className="sm:col-span-2">
              <Input
                id="address"
                name="address"
                value={formData.address}
                onChange={handleChange}
                placeholder="Số nhà, đường, phường/xã..."
              />
            </Field>
            <Field id="password" label="Mật khẩu" required className="sm:col-span-2">
              <div className="relative">
                <Input
                  id="password"
                  name="password"
                  type={showPassword ? "text" : "password"}
                  value={formData.password}
                  onChange={handleChange}
                  placeholder="Ít nhất 6 ký tự, gồm chữ cái và số"
                  className="pr-10"
                  autoComplete="new-password"
                  required
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-label={showPassword ? "Ẩn mật khẩu" : "Hiện mật khẩu"}
                  className="absolute inset-y-0 right-0 flex items-center px-3 text-ink-subtle hover:text-ink"
                >
                  {showPassword ? <Eye size={18} aria-hidden="true" /> : <EyeOff size={18} aria-hidden="true" />}
                </button>
              </div>
            </Field>
          </div>

          <div className="flex flex-col gap-2.5 pt-2 sm:flex-row">
            <Button type="submit" size="lg" className="flex-1" disabled={isLoading}>
              {isLoading ? "Đang xử lý..." : "Đăng ký"}
            </Button>
            <Button type="button" variant="secondary" size="lg" className="sm:w-32" onClick={() => navigate("/login")}>
              Hủy
            </Button>
          </div>
        </form>

        <p className="mt-6 text-center text-sm text-ink-muted">
          Đã có tài khoản?{" "}
          <Link to="/login" className="font-semibold text-accent-700 hover:underline">
            Đăng nhập ngay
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

export default SignUp;
