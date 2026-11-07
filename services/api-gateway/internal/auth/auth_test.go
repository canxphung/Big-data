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

func serve(path, authz string) int {
	h := NewAuthMiddleware(mgr(), zap.NewNop()).Authenticate(
		http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(200) }))
	req := httptest.NewRequest("GET", path, nil)
	if authz != "" {
		req.Header.Set("Authorization", authz)
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	return rec.Code
}

func TestPublicPathMatching(t *testing.T) {
	cases := map[string]bool{
		"/":                                       true,
		"/health":                                 true,
		"/api/v1/user-auth/auth/login":            true,
		"/api/v1/user-auth/auth/login/":           true,
		"/api/v1/core-operations/docs/x":          true,
		"/api/v1/core-operations/docsx":           false,
		"/api/v1/core-operations/control/pump/on": false,
		"/api/v1/core-operations/bigdata/zones":   false,
		"/anything":                               false,
		"/admin":                                  false,
		"/api/v1/unknown":                         false,
		"/healthz":                                false,
	}
	for p, want := range cases {
		if got := isPublicPath(p); got != want {
			t.Errorf("isPublicPath(%q)=%v want %v", p, got, want)
		}
	}
}

func TestMiddleware(t *testing.T) {
	prot := "/api/v1/core-operations/control/pump/on"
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
	if c := serve(prot, "Bearer "+authToken("access", "user", time.Hour)); c != 200 {
		t.Errorf("valid access: %d", c)
	}
	if c := serve("/api/v1/user-auth/auth/login", ""); c != 200 {
		t.Errorf("login must be public: %d", c)
	}
}

func TestSubjectMapsToUserID(t *testing.T) {
	c, err := mgr().ValidateToken(authToken("access", "admin", time.Hour))
	if err != nil || c.UserID != "u1" || c.Role != "admin" {
		t.Fatalf("claims=%+v err=%v", c, err)
	}
}
