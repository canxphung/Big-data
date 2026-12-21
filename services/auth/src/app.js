// app.js
const express = require('express');
const cors = require('cors');
const helmet = require('helmet');
const compression = require('compression');
const statusMonitor = require('express-status-monitor');
const swaggerUi = require('swagger-ui-express');

const config = require('./infrastructure/config');
const logger = require('./infrastructure/logging/logger');
const httpLogger = require('./infrastructure/middlewares/http-logger.middleware');
const { rateLimiter, speedLimiter } = require('./infrastructure/middlewares/rate-limit.middleware');
const apiVersionMiddleware = require('./infrastructure/middlewares/api-version.middleware');
const swaggerSpec = require('./infrastructure/config/swagger');

// Import routes
const userRoutes = require('./api/user.routes');
const authRoutes = require('./api/auth.routes');
const permissionRoutes = require('./api/permission.routes');
const roleRoutes = require('./api/role.routes');
const userRoleRoutes = require('./api/user-role.routes');
const monitoringRoutes = require('./api/monitoring.routes');
const internalTelegramRoutes = require('./api/internal-telegram.routes');
const telegramLinksRoutes = require('./api/telegram-links.routes');

// Khởi tạo app
const app = express();

// ----------------------------------------------------
// THÊM DÒNG NÀY ĐỂ TIN TƯỞNG PROXY
// Cấu hình Express để tin tưởng header X-Forwarded-For từ proxy.
// Chuỗi thực tế: client → (Caddy trên server) → nginx (web) → Go gateway → service này.
// Đếm cố định 1 hop làm req.ip luôn là IP container nginx → mọi người dùng chung một bucket
// rate limit. Tin các địa chỉ nội bộ (loopback/link-local/private: mạng Docker) để req.ip là
// địa chỉ công khai gần nhất bên phải, tức IP client thật. Proxy biên (nginx/Caddy) phải ghi
// đè X-Forwarded-For từ client để không bị giả mạo (xem apps/web/nginx.conf).
// Ghi đè bằng env TRUST_PROXY nếu triển khai khác (giá trị theo cú pháp 'trust proxy' của Express).
app.set('trust proxy', process.env.TRUST_PROXY || 'loopback, linklocal, uniquelocal');
// ----------------------------------------------------

// Thiết lập status monitor (trang /status). Không bật khi chạy test: status monitor gọi pidusage mỗi giây,
// và pidusage giữ một setInterval không unref, nên Jest không tự thoát nếu bộ test chạy quá 1 giây.
if (config.env !== 'test') {
  app.use(statusMonitor());
}

// HTTP request logging
app.use(httpLogger);

// Middleware cơ bản
app.use(helmet()); // Bảo mật HTTP headers
// Route nội bộ cho bot Telegram: ngoài /api/v1 (gateway không proxy), không CORS/rate-limit trình duyệt.
app.use('/internal/telegram', internalTelegramRoutes);
app.use(cors(config.cors)); // Xử lý CORS
app.use(express.json({ limit: '1mb' })); // Parse JSON requests
app.use(express.urlencoded({ extended: true, limit: '1mb' }));
app.use(compression()); // Nén response

// API version handling
app.use(apiVersionMiddleware('1.0.0'));

// Rate limiting
app.use(speedLimiter);
app.use(rateLimiter);

// Swagger documentation
app.use(`${config.apiPrefix}/docs`, swaggerUi.serve, swaggerUi.setup(swaggerSpec));

// Đăng ký routes
app.use(`${config.apiPrefix}/auth`, authRoutes);
app.use(`${config.apiPrefix}/users/me/telegram`, telegramLinksRoutes);
app.use(`${config.apiPrefix}/users`, userRoutes);
app.use(`${config.apiPrefix}/permissions`, permissionRoutes);
app.use(`${config.apiPrefix}/roles`, roleRoutes);
app.use(`${config.apiPrefix}/users`, userRoleRoutes);
app.use(`${config.apiPrefix}/monitoring`, monitoringRoutes);
// Route mặc định
app.get('/', (req, res) => {
  res.status(200).json({
    service: 'User & Auth Service',
    version: '1.0.0',
    apiDocs: `${config.apiPrefix}/docs`
  });
});

// Error handling middleware
app.use((err, req, res, next) => {
  logger.error(`Error: ${err.message}`);
  logger.error(err.stack);
  
  res.status(err.status || 500).json({
    error: 'Internal Server Error',
    message: config.env === 'development' ? err.message : 'Something went wrong'
  });
});

// 404 handler
app.use((req, res) => {
  logger.warn(`Route not found: ${req.method} ${req.originalUrl}`);
  res.status(404).json({ error: 'Not Found' });
});

module.exports = app;
