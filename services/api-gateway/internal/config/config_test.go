package config

import (
	"os"
	"reflect"
	"strings"
	"testing"
)

func TestValidateJWTSecret(t *testing.T) {
	rejected := []string{
		"",
		"dev-secret-key-change-in-production",
		"YOUR-SECRET-KEY-HERE-CHANGE-THIS-IN-PRODUCTION",
		"changeme",
		strings.Repeat("a", MinJWTSecretLength-1),
	}
	for _, secret := range rejected {
		if ValidateJWTSecret(secret) == nil {
			t.Errorf("secret %q must be rejected", secret)
		}
	}
	if err := ValidateJWTSecret(strings.Repeat("ab", MinJWTSecretLength)); err != nil {
		t.Errorf("strong secret rejected: %v", err)
	}
}

func TestParseRoles(t *testing.T) {
	got := ParseRoles(" admin, manager ,,")
	if want := []string{"admin", "manager"}; !reflect.DeepEqual(got, want) {
		t.Errorf("ParseRoles=%v want %v", got, want)
	}
	if len(ParseRoles(" , ")) != 0 {
		t.Error("blank role list must be empty")
	}
}

func TestParseListAcceptsYAMLListAndEnvString(t *testing.T) {
	want := []string{"http://localhost:5173", "http://127.0.0.1:5173"}
	for name, value := range map[string]interface{}{
		"env string":  "http://localhost:5173, http://127.0.0.1:5173",
		"yaml list":   []interface{}{"http://localhost:5173", " http://127.0.0.1:5173 "},
		"string list": []string{"http://localhost:5173", "http://127.0.0.1:5173"},
	} {
		if got := ParseList(value); !reflect.DeepEqual(got, want) {
			t.Errorf("%s: ParseList=%v want %v", name, got, want)
		}
	}
	if ParseList(nil) != nil {
		t.Error("missing value must give no origins")
	}
}

// config.yaml khai báo cors.allowedOrigins dạng list: chạy ngoài compose (không có CORS_ALLOWED_ORIGINS) vẫn phải ra
// đúng các origin đó, không phải danh sách rỗng.
func TestLoadConfigReadsCORSListFromConfigFile(t *testing.T) {
	t.Setenv("CORS_ALLOWED_ORIGINS", "")
	os.Unsetenv("CORS_ALLOWED_ORIGINS")
	t.Setenv("JWT_SECRET_KEY", strings.Repeat("ab", MinJWTSecretLength))
	cfg := LoadConfig()
	if len(cfg.CORS.AllowedOrigins) == 0 {
		t.Fatal("config.yaml origins were dropped")
	}
	t.Setenv("CORS_ALLOWED_ORIGINS", "http://a.test,http://b.test")
	if got := LoadConfig().CORS.AllowedOrigins; !reflect.DeepEqual(got, []string{"http://a.test", "http://b.test"}) {
		t.Errorf("env override: %v", got)
	}
}
