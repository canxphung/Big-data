package config

import (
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
