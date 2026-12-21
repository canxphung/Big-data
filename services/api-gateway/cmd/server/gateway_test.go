package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/canxphung/DA_CNPM_242/api_gateway/internal/auth"
	"github.com/canxphung/DA_CNPM_242/api_gateway/internal/config"
	"github.com/canxphung/DA_CNPM_242/api_gateway/internal/middleware"
	"github.com/gorilla/mux"
	"go.uber.org/zap"
)

func TestLoginThenAPIAndPathRewrite(t *testing.T) {
	logger := zap.NewNop()
	jwtManager := auth.NewJWTManager(&config.JWTConfig{SecretKey: "gateway-test-secret", ExpirationMinutes: 5})
	token, err := jwtManager.GenerateToken("user-1", "user")
	if err != nil {
		t.Fatal(err)
	}

	authBackend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.URL.Path != "/api/v1/auth/login" {
			http.Error(w, "unexpected auth request", http.StatusBadRequest)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"tokens": map[string]string{"accessToken": token}})
	}))
	defer authBackend.Close()

	coreCalled := false
	coreBackend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		coreCalled = true
		if r.URL.Path != "/api/bigdata/zones" {
			http.Error(w, "unexpected core path", http.StatusBadRequest)
			return
		}
		if r.Header.Get("Authorization") != "Bearer "+token {
			http.Error(w, "missing bearer token", http.StatusUnauthorized)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"zones":[]}`))
	}))
	defer coreBackend.Close()
	aiBackend := httptest.NewServer(http.NotFoundHandler())
	defer aiBackend.Close()

	cfg := &config.Config{
		Services: config.ServicesConfig{
			UserAuthServiceURL:      authBackend.URL,
			CoreOperationServiceURL: coreBackend.URL,
			AIServiceURL:            aiBackend.URL,
		},
		Auth: config.AuthConfig{CoreWriteRoles: []string{"admin", "manager"}},
	}
	router := mux.NewRouter()
	router.Use(middleware.NewCORSMiddleware([]string{"http://localhost:5173"}, logger).EnableCORS)
	api := router.PathPrefix("/api/v1").Subrouter()
	api.Use(auth.NewAuthMiddleware(jwtManager, logger).Authenticate)
	api.Use(auth.RequireRoleForWrites(cfg.Auth.CoreWriteRoles, logger))
	setupServiceHandlers(api, cfg, logger)

	login := httptest.NewRequest(http.MethodPost, "/api/v1/user-auth/auth/login", nil)
	login.Header.Set("Origin", "http://localhost:5173")
	loginResponse := httptest.NewRecorder()
	router.ServeHTTP(loginResponse, login)
	if loginResponse.Code != http.StatusOK {
		t.Fatalf("login status = %d, body = %s", loginResponse.Code, loginResponse.Body.String())
	}
	var body struct {
		Tokens struct {
			AccessToken string `json:"accessToken"`
		} `json:"tokens"`
	}
	if err := json.Unmarshal(loginResponse.Body.Bytes(), &body); err != nil || body.Tokens.AccessToken == "" {
		t.Fatalf("invalid login response: %v", err)
	}

	request := httptest.NewRequest(http.MethodGet, "/api/v1/core-operations/bigdata/zones", nil)
	request.Header.Set("Authorization", "Bearer "+body.Tokens.AccessToken)
	request.Header.Set("Origin", "http://localhost:5173")
	response := httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusOK || !coreCalled {
		t.Fatalf("API status = %d, core called = %v, body = %s", response.Code, coreCalled, response.Body.String())
	}
	if got := response.Header().Get("Access-Control-Allow-Origin"); got != "http://localhost:5173" {
		t.Errorf("Allow-Origin = %q", got)
	}
}

func TestProtectedAPIRejectsAnonymousRequest(t *testing.T) {
	jwtManager := auth.NewJWTManager(&config.JWTConfig{SecretKey: "gateway-test-secret", ExpirationMinutes: 5})
	handler := auth.NewAuthMiddleware(jwtManager, zap.NewNop()).Authenticate(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
	}))
	request := httptest.NewRequest(http.MethodGet, "/api/v1/core-operations/bigdata/zones", nil)
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, request)
	if response.Code != http.StatusUnauthorized {
		t.Fatalf("status = %d, want 401", response.Code)
	}
}

func TestGatewayStripsSpoofedIdentityAndProtectsAuditLog(t *testing.T) {
	logger := zap.NewNop()
	jwtManager := auth.NewJWTManager(&config.JWTConfig{SecretKey: "gateway-test-secret", ExpirationMinutes: 5})
	userToken, err := jwtManager.GenerateToken("u-viewer", "user")
	if err != nil {
		t.Fatal(err)
	}
	managerToken, err := jwtManager.GenerateToken("u02", "manager")
	if err != nil {
		t.Fatal(err)
	}

	var gotUserID, gotUserRole, gotGatewaySecret string
	coreBackend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotUserID = r.Header.Get(auth.HeaderAuthUserID)
		gotUserRole = r.Header.Get(auth.HeaderAuthUserRole)
		gotGatewaySecret = r.Header.Get(auth.HeaderGatewayAuthToken)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"items":[]}`))
	}))
	defer coreBackend.Close()
	authBackend := httptest.NewServer(http.NotFoundHandler())
	defer authBackend.Close()
	aiBackend := httptest.NewServer(http.NotFoundHandler())
	defer aiBackend.Close()

	t.Setenv("CORE_GATEWAY_SECRET", "gw-shared-secret-test")
	cfg := &config.Config{
		Services: config.ServicesConfig{
			UserAuthServiceURL:      authBackend.URL,
			CoreOperationServiceURL: coreBackend.URL,
			AIServiceURL:            aiBackend.URL,
		},
		Auth: config.AuthConfig{CoreWriteRoles: []string{"admin", "manager"}},
	}
	router := mux.NewRouter()
	api := router.PathPrefix("/api/v1").Subrouter()
	api.Use(auth.NewAuthMiddleware(jwtManager, logger).Authenticate)
	api.Use(auth.RequireRoleForWrites(cfg.Auth.CoreWriteRoles, logger))
	setupServiceHandlers(api, cfg, logger)

	// 1. Public route: header giả mạo từ client phải bị xóa.
	pubReq := httptest.NewRequest(http.MethodGet, "/api/v1/core-operations/system/config", nil)
	pubReq.Header.Set(auth.HeaderAuthUserID, "spoofed-admin")
	pubReq.Header.Set(auth.HeaderAuthUserRole, "admin")
	pubReq.Header.Set(auth.HeaderGatewayAuthToken, "spoofed-secret")
	pubRes := httptest.NewRecorder()
	router.ServeHTTP(pubRes, pubReq)
	if pubRes.Code != http.StatusOK {
		t.Fatalf("public status = %d", pubRes.Code)
	}
	if gotUserID != "" || gotUserRole != "" || gotGatewaySecret != "" {
		t.Fatalf("spoofed headers leaked on public route: id=%q role=%q secret=%q", gotUserID, gotUserRole, gotGatewaySecret)
	}

	// 2. Audit log, CSV export và phân tích hiệu quả tưới: không token -> 401; role user -> 403; manager -> 200 với header tin cậy.
	for _, path := range []string{
		"/api/v1/core-operations/audit-log",
		"/api/v1/core-operations/audit-log/export",
		"/api/v1/core-operations/irrigation-analytics/weekly",
		"/api/v1/core-operations/irrigation-analytics/runs",
		"/api/v1/core-operation/irrigation-analytics/weekly",
	} {
		anonReq := httptest.NewRequest(http.MethodGet, path, nil)
		anonRes := httptest.NewRecorder()
		router.ServeHTTP(anonRes, anonReq)
		if anonRes.Code != http.StatusUnauthorized {
			t.Fatalf("%s anon status = %d, want 401", path, anonRes.Code)
		}

		userReq := httptest.NewRequest(http.MethodGet, path, nil)
		userReq.Header.Set("Authorization", "Bearer "+userToken)
		userReq.Header.Set(auth.HeaderAuthUserRole, "admin")
		userRes := httptest.NewRecorder()
		router.ServeHTTP(userRes, userReq)
		if userRes.Code != http.StatusForbidden {
			t.Fatalf("%s user status = %d, want 403", path, userRes.Code)
		}

		mgrReq := httptest.NewRequest(http.MethodGet, path, nil)
		mgrReq.Header.Set("Authorization", "Bearer "+managerToken)
		mgrReq.Header.Set(auth.HeaderAuthUserID, "spoofed-u99")
		mgrReq.Header.Set(auth.HeaderAuthUserRole, "admin")
		mgrRes := httptest.NewRecorder()
		router.ServeHTTP(mgrRes, mgrReq)
		if mgrRes.Code != http.StatusOK {
			t.Fatalf("%s manager status = %d, want 200", path, mgrRes.Code)
		}
		if gotUserID != "u02" || gotUserRole != "manager" || gotGatewaySecret != "gw-shared-secret-test" {
			t.Fatalf("%s trusted headers wrong: id=%q role=%q secret=%q", path, gotUserID, gotUserRole, gotGatewaySecret)
		}
	}
}
