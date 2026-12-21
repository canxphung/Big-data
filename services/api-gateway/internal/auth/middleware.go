package auth

import (
	"context"
	"net/http"
	"strings"

	"go.uber.org/zap"
)

// User context key được dùng để lưu trữ thông tin người dùng đã xác thực vào context của request
type contextKey string

const userContextKey contextKey = "user"

// User represents the authenticated user (thông tin được lấy từ JWT)
type User struct {
	ID   string
	Role string
}

// AuthMiddleware provides JWT authentication middleware
type AuthMiddleware struct {
	jwtManager *JWTManager
	logger     *zap.Logger
}

// NewAuthMiddleware creates a new auth middleware
func NewAuthMiddleware(jwtManager *JWTManager, logger *zap.Logger) *AuthMiddleware {
	return &AuthMiddleware{
		jwtManager: jwtManager,
		logger:     logger,
	}
}

// Đường dẫn công khai được so khớp CHÍNH XÁC (bỏ qua dấu "/" cuối); tiền tố so khớp theo
// ranh giới đoạn ("/docs" khớp "/docs/x" nhưng không khớp "/docsx").
//
// Mặc định một đường dẫn công khai chỉ công khai cho GET/HEAD: cùng một path ở core có thể
// vừa có GET đọc vừa có PUT/POST ghi (ví dụ /system/config, /control/schedules, /control/auto),
// nên KHÔNG được mở công khai theo path mà bỏ qua method.

// publicAnyMethodPaths: endpoint tự xử lý xác thực (đăng nhập/đăng ký/làm mới token, đều là POST).
var publicAnyMethodPaths = []string{
	"/api/v1/user-auth/auth/login",
	"/api/v1/user-auth/auth/admin/login",
	"/api/v1/user-auth/auth/register",
	"/api/v1/user-auth/auth/refresh-token",
}

// publicAnyMethodPrefixes: backend tự kiểm tra token và quyền cho mọi route bên dưới.
var publicAnyMethodPrefixes = []string{
	"/api/v1/user-auth/users",
}

// publicReadPaths: chỉ công khai cho GET/HEAD.
var publicReadPaths = []string{
	// Gateway
	"/",
	"/health",
	"/metrics",
	"/api/v1/health",

	// User & Auth Service
	"/api/v1/user-auth/auth",
	"/api/v1/user-auth/auth/docs",
	"/api/v1/user-auth/monitoring/health",

	// Core Operations Service (cả hai dạng tiền tố "/core-operations" và "/core-operation")
	"/api/v1/core-operations", "/api/v1/core-operation",
	"/api/v1/core-operations/health", "/api/v1/core-operation/health",
	"/api/v1/core-operations/version", "/api/v1/core-operation/version",
	"/api/v1/core-operations/docs", "/api/v1/core-operation/docs",
	"/api/v1/core-operations/system/config", "/api/v1/core-operation/system/config",
	"/api/v1/core-operations/sensors", "/api/v1/core-operation/sensors",
	"/api/v1/core-operations/sensors/collect", "/api/v1/core-operation/sensors/collect",
	"/api/v1/core-operations/sensors/snapshot", "/api/v1/core-operation/sensors/snapshot",
	"/api/v1/core-operations/sensors/light", "/api/v1/core-operation/sensors/light",
	"/api/v1/core-operations/sensors/temperature", "/api/v1/core-operation/sensors/temperature",
	"/api/v1/core-operations/sensors/humidity", "/api/v1/core-operation/sensors/humidity",
	"/api/v1/core-operations/sensors/soil_moisture", "/api/v1/core-operation/sensors/soil_moisture",
	"/api/v1/core-operations/sensors/analyze/soil_moisture", "/api/v1/core-operation/sensors/analyze/soil_moisture",
	"/api/v1/core-operations/control/status", "/api/v1/core-operation/control/status",
	"/api/v1/core-operations/control/pump/status", "/api/v1/core-operation/control/pump/status",
	"/api/v1/core-operations/control/schedules", "/api/v1/core-operation/control/schedules",
	"/api/v1/core-operations/control/auto", "/api/v1/core-operation/control/auto",

	// Greenhouse AI Service
	"/api/v1/greenhouse-ai",
	"/api/v1/greenhouse-ai/health",
	"/api/v1/greenhouse-ai/docs",
	"/api/v1/greenhouse-ai/api/sensors/current",
	"/api/v1/greenhouse-ai/api/sensors/history",
	"/api/v1/greenhouse-ai/api/analytics/model-performance",
}

// publicReadPrefixes: chỉ công khai cho GET/HEAD.
var publicReadPrefixes = []string{
	"/api/v1/user-auth/auth/docs",
	"/api/v1/core-operations/docs", "/api/v1/core-operation/docs",
	"/api/v1/greenhouse-ai/docs",
}

// coreServicePrefixes: các thao tác ghi tới đây cần role được phép (xem RequireRoleForWrites).
var coreServicePrefixes = []string{"/api/v1/core-operations", "/api/v1/core-operation"}

// auditReadPrefixes: GET/HEAD nhật ký điều khiển, xuất CSV và phân tích hiệu quả tưới cũng yêu cầu role trong CORE_WRITE_ROLES.
var auditReadPrefixes = []string{
	"/api/v1/core-operations/audit-log",
	"/api/v1/core-operation/audit-log",
	"/api/v1/core-operations/irrigation-analytics",
	"/api/v1/core-operation/irrigation-analytics",
}

// Header danh tính nội bộ chỉ do gateway gắn từ JWT context; mọi giá trị client gửi đều bị xóa.
const (
	HeaderAuthUserID       = "X-Auth-User-ID"
	HeaderAuthUserRole     = "X-Auth-User-Role"
	HeaderGatewayAuthToken = "X-Gateway-Auth-Secret"
)

// StripIdentityHeaders loại bỏ header danh tính/kênh nội bộ do client tự khai.
func StripIdentityHeaders(h http.Header) {
	h.Del(HeaderAuthUserID)
	h.Del(HeaderAuthUserRole)
	h.Del(HeaderGatewayAuthToken)
}

func trimSlash(p string) string {
	if len(p) > 1 {
		return strings.TrimRight(p, "/")
	}
	return p
}

func matchesPath(path string, exact, prefixes []string) bool {
	norm := trimSlash(path)
	for _, p := range exact {
		if norm == trimSlash(p) {
			return true
		}
	}
	for _, p := range prefixes {
		if norm == p || strings.HasPrefix(path, p+"/") {
			return true
		}
	}
	return false
}

func isReadMethod(method string) bool {
	return method == http.MethodGet || method == http.MethodHead
}

// isPublicRequest cho biết request có được bỏ qua kiểm tra JWT hay không.
func isPublicRequest(method, path string) bool {
	if matchesPath(path, publicAnyMethodPaths, publicAnyMethodPrefixes) {
		return true
	}
	return isReadMethod(method) && matchesPath(path, publicReadPaths, publicReadPrefixes)
}

// Authenticate là một middleware xác thực JWT.
// Nó cho phép các request công khai (path + method) đi qua mà không cần xác thực.
func (m *AuthMiddleware) Authenticate(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Không bao giờ tin header danh tính nội bộ từ client gửi lên.
		StripIdentityHeaders(r.Header)

		// Always allow OPTIONS requests (CORS preflight) to pass through
		if r.Method == http.MethodOptions {
			next.ServeHTTP(w, r)
			return
		}

		if isPublicRequest(r.Method, r.URL.Path) {
			m.logger.Debug("Public request, no authentication required",
				zap.String("path", r.URL.Path),
				zap.String("method", r.Method),
			)
			next.ServeHTTP(w, r)
			return
		}

		authHeader := r.Header.Get("Authorization")
		if authHeader == "" {
			http.Error(w, "Authorization header required", http.StatusUnauthorized)
			return
		}

		// Định dạng expected: "Bearer {token}"
		authParts := strings.Split(authHeader, " ")
		if len(authParts) != 2 || authParts[0] != "Bearer" {
			m.logger.Warn("Invalid authorization header format", zap.String("path", r.URL.Path))
			http.Error(w, "Invalid authorization format", http.StatusUnauthorized)
			return
		}

		claims, err := m.jwtManager.ValidateToken(authParts[1])
		if err != nil {
			m.logger.Warn("Invalid or expired token",
				zap.Error(err),
				zap.String("path", r.URL.Path),
				zap.String("client_ip", r.RemoteAddr),
			)
			http.Error(w, "Invalid or expired token", http.StatusUnauthorized)
			return
		}

		user := &User{ID: claims.UserID, Role: claims.Role}
		ctx := context.WithValue(r.Context(), userContextKey, user)
		next.ServeHTTP(w, r.WithContext(ctx))
	})
}

// RequireRoleForWrites chặn thao tác ghi (mọi method khác GET/HEAD/OPTIONS) tới core-operations
// và thao tác đọc/xuất nhật ký điều khiển (/audit-log) nếu người dùng không có role trong allowedRoles.
// Phải gắn SAU Authenticate.
func RequireRoleForWrites(allowedRoles []string, logger *zap.Logger) func(http.Handler) http.Handler {
	allowed := make(map[string]bool, len(allowedRoles))
	for _, role := range allowedRoles {
		if role = strings.TrimSpace(role); role != "" {
			allowed[role] = true
		}
	}
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			isAuditRead := isReadMethod(r.Method) && matchesPath(r.URL.Path, nil, auditReadPrefixes)
			isCoreWrite := !isReadMethod(r.Method) && r.Method != http.MethodOptions &&
				matchesPath(r.URL.Path, nil, coreServicePrefixes)
			if !isAuditRead && !isCoreWrite {
				next.ServeHTTP(w, r)
				return
			}
			user := GetUserFromContext(r.Context())
			if user == nil {
				http.Error(w, "Authorization header required", http.StatusUnauthorized)
				return
			}
			if !allowed[user.Role] {
				logger.Warn("Access to core denied for role",
					zap.String("user_id", user.ID),
					zap.String("role", user.Role),
					zap.String("method", r.Method),
					zap.String("path", r.URL.Path),
				)
				http.Error(w, "Insufficient role for this operation", http.StatusForbidden)
				return
			}
			next.ServeHTTP(w, r)
		})
	}
}

// GetUserFromContext extracts the user from the request context.
func GetUserFromContext(ctx context.Context) *User {
	user, ok := ctx.Value(userContextKey).(*User)
	if !ok {
		return nil
	}
	return user
}
