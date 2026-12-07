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
