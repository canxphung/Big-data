package auth

import (
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/canxphung/DA_CNPM_242/api_gateway/internal/config"
	"github.com/golang-jwt/jwt/v5"
	"go.uber.org/zap"
)

const secret = "test-secret"

func mgr() *JWTManager {
	return NewJWTManager(&config.JWTConfig{SecretKey: secret, ExpirationMinutes: 5, RefreshExpirationHours: 1})
}

// Token giống hệt định dạng auth service cấp (sub/type/role).
func authToken(typ, role string, exp time.Duration) string {
	t := jwt.NewWithClaims(jwt.SigningMethodHS256, jwt.MapClaims{
		"sub": "u1", "role": role, "type": typ, "exp": time.Now().Add(exp).Unix(),
	})
	s, _ := t.SignedString([]byte(secret))
	return s
}

var writeRoles = []string{"admin", "manager"}

// serveMethod chạy đúng chuỗi middleware như main.go: Authenticate → RequireRoleForWrites.
func serveMethod(method, path, authz string) int {
	ok := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(200) })
	h := NewAuthMiddleware(mgr(), zap.NewNop()).Authenticate(RequireRoleForWrites(writeRoles, zap.NewNop())(ok))
	req := httptest.NewRequest(method, path, nil)
	if authz != "" {
		req.Header.Set("Authorization", authz)
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	return rec.Code
}

func serve(path, authz string) int { return serveMethod("GET", path, authz) }

func bearer(role string) string { return "Bearer " + authToken("access", role, time.Hour) }

func TestPublicRequestMatching(t *testing.T) {
	cases := []struct {
		method, path string
		want         bool
	}{
		{"GET", "/", true},
		{"GET", "/health", true},
		{"POST", "/api/v1/user-auth/auth/login", true},
		{"POST", "/api/v1/user-auth/auth/login/", true},
		{"POST", "/api/v1/user-auth/auth/register", true},
		{"GET", "/api/v1/core-operations/docs/x", true},
		{"GET", "/api/v1/core-operations/docsx", false},
		{"POST", "/api/v1/core-operations/control/pump/on", false},
		{"GET", "/api/v1/core-operations/bigdata/zones", false},
		{"GET", "/anything", false},
		{"GET", "/admin", false},
		{"GET", "/api/v1/unknown", false},
		{"GET", "/healthz", false},
		// Path công khai để đọc KHÔNG được công khai cho method ghi (lỗ hổng đã khai thác được).
		{"GET", "/api/v1/core-operations/system/config", true},
		{"HEAD", "/api/v1/core-operations/system/config", true},
		{"PUT", "/api/v1/core-operations/system/config", false},
		{"GET", "/api/v1/core-operations/control/schedules", true},
		{"POST", "/api/v1/core-operations/control/schedules", false},
		{"GET", "/api/v1/core-operations/control/auto", true},
		{"PUT", "/api/v1/core-operations/control/auto", false},
		{"PUT", "/api/v1/core-operation/control/auto/", false},
		{"DELETE", "/api/v1/core-operations/docs/x", false},
	}
	for _, c := range cases {
		if got := isPublicRequest(c.method, c.path); got != c.want {
			t.Errorf("isPublicRequest(%s %q)=%v want %v", c.method, c.path, got, c.want)
		}
	}
}

func TestMiddleware(t *testing.T) {
	prot := "/api/v1/core-operations/system/info"
	if c := serve(prot, ""); c != 401 {
		t.Errorf("anonymous: %d", c)
	}
	if c := serve("/anything", ""); c != 401 {
		t.Errorf("anonymous on /anything: %d", c)
	}
	if c := serve(prot, "Bearer garbage"); c != 401 {
		t.Errorf("garbage: %d", c)
	}
	if c := serve(prot, "Bearer "+authToken("access", "user", -time.Minute)); c != 401 {
		t.Errorf("expired: %d", c)
	}
	if c := serve(prot, "Bearer "+authToken("refresh", "user", time.Hour)); c != 401 {
		t.Errorf("refresh token accepted: %d", c)
	}
	if c := serve(prot, bearer("user")); c != 200 {
		t.Errorf("valid access: %d", c)
	}
	if c := serveMethod("POST", "/api/v1/user-auth/auth/login", ""); c != 200 {
		t.Errorf("login must be public: %d", c)
	}
}

func TestAnonymousWritesToPublicReadPathsRejected(t *testing.T) {
	for _, r := range []struct{ method, path string }{
		{"PUT", "/api/v1/core-operations/system/config"},
		{"POST", "/api/v1/core-operations/control/schedules"},
		{"PUT", "/api/v1/core-operations/control/auto"},
		{"POST", "/api/v1/core-operations/control/pump/on"},
	} {
		if c := serveMethod(r.method, r.path, ""); c != 401 {
			t.Errorf("anonymous %s %s: %d want 401", r.method, r.path, c)
		}
	}
	if c := serve("/api/v1/core-operations/control/schedules", ""); c != 200 {
		t.Errorf("anonymous read of schedules: %d want 200", c)
	}
}

func TestCoreWritesRequireRole(t *testing.T) {
	writes := []struct{ method, path string }{
		{"POST", "/api/v1/core-operations/control/pump/on"},
		{"POST", "/api/v1/core-operations/control/system/stop"},
		{"POST", "/api/v1/core-operations/system/config/reset"},
		{"PUT", "/api/v1/core-operations/system/config"},
		{"DELETE", "/api/v1/core-operation/control/schedules/s1"},
	}
	for _, w := range writes {
		if c := serveMethod(w.method, w.path, bearer("user")); c != 403 {
			t.Errorf("role user %s %s: %d want 403", w.method, w.path, c)
		}
		for _, role := range writeRoles {
			if c := serveMethod(w.method, w.path, bearer(role)); c != 200 {
				t.Errorf("role %s %s %s: %d want 200", role, w.method, w.path, c)
			}
		}
	}
	if c := serveMethod("POST", "/api/v1/core-operations/control/pump/on", bearer("")); c != 403 {
		t.Errorf("token without role: %d want 403", c)
	}
	// Đọc vẫn mở cho user thường; ghi tới service khác (auth tự kiểm tra quyền) không bị chặn ở đây.
	if c := serve("/api/v1/core-operations/system/info", bearer("user")); c != 200 {
		t.Errorf("user read core: %d want 200", c)
	}
	if c := serveMethod("POST", "/api/v1/user-auth/auth/logout", bearer("user")); c != 200 {
		t.Errorf("user write to auth service: %d want 200", c)
	}
}

func TestSubjectMapsToUserID(t *testing.T) {
	c, err := mgr().ValidateToken(authToken("access", "admin", time.Hour))
	if err != nil || c.UserID != "u1" || c.Role != "admin" {
		t.Fatalf("claims=%+v err=%v", c, err)
	}
}
