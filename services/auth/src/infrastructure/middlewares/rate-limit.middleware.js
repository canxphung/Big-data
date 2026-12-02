const rateLimit = require('express-rate-limit');
const slowDown = require('express-slow-down');

// Giới hạn số lượng request
const rateLimiter = rateLimit({
  windowMs: 15 * 60 * 1000, // 15 phút
  max: 100, // giới hạn mỗi IP tối đa 100 request trong 15 phút
  standardHeaders: true, // Trả về thông tin rate limit trong header `RateLimit-*`
  legacyHeaders: false, // Vô hiệu hóa header `X-RateLimit-*`
  message: {
    error: 'Quá nhiều yêu cầu từ địa chỉ IP này, vui lòng thử lại sau 15 phút'
  }
});

// Middleware làm chậm các request quá mức
const speedLimiter = slowDown({
  windowMs: 15 * 60 * 1000, // 15 phút
  delayAfter: 50, // bắt đầu làm chậm sau 50 request
  delayMs: () => 500,    // ✔ static 500 ms
  maxDelayMs: 2000       // ✔ giờ sẽ hiệu lực
});

// Đăng nhập: chỉ đếm lần thất bại (status >= 400) để chống dò mật khẩu mà không chặn người dùng đúng.
// Key là IP client thật; đúng chỉ khi 'trust proxy' được cấu hình theo chuỗi proxy (xem app.js).
const loginLimiter = rateLimit({
  windowMs: 15 * 60 * 1000, // 15 phút
  limit: 10,
  skipSuccessfulRequests: true,
  standardHeaders: true,
  legacyHeaders: false,
  message: {
    error: 'Quá nhiều lần đăng nhập sai, vui lòng thử lại sau 15 phút'
  }
});

// Đăng ký: giới hạn số tài khoản tạo mới từ một IP.
const registerLimiter = rateLimit({
  windowMs: 60 * 60 * 1000, // 1 giờ
  limit: 10,
  standardHeaders: true,
  legacyHeaders: false,
  message: {
    error: 'Quá nhiều yêu cầu đăng ký, vui lòng thử lại sau 1 giờ'
  }
});

module.exports = {
  rateLimiter,
  speedLimiter,
  loginLimiter,
  registerLimiter
};