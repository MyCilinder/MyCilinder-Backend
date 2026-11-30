package config

import (
	"strings"
	"testing"
	"time"

	libconfig "github.com/MyCilinder/MyCilinder-Backend/libs/go/config"
)

func valid() map[string]string {
	return map[string]string{
		"DATABASE_URL":         "postgres://x@y/z",
		"COGNITO_USER_POOL_ID": "us-east-1_abc",
		"COGNITO_CLIENT_ID":    "client",
	}
}

func TestDefaults(t *testing.T) {
	cfg, err := Load(libconfig.FromMap(valid()))
	if err != nil {
		t.Fatal(err)
	}
	if cfg.Port != 8000 || cfg.ReadLimit != 100 || cfg.WriteLimit != 20 || cfg.LimitWindow != time.Minute {
		t.Errorf("unexpected defaults: %+v", cfg)
	}
	if cfg.FlushInterval != 5*time.Second || cfg.ReconcileInterval != time.Hour || !cfg.JobsEnabled {
		t.Errorf("unexpected job defaults: %+v", cfg)
	}
	if cfg.DatabaseReaderURL != cfg.DatabaseURL || cfg.OperatorsGroup != "operators" {
		t.Errorf("unexpected defaults: %+v", cfg)
	}
}

func TestAllProblemsReportedTogether(t *testing.T) {
	_, err := Load(libconfig.FromMap(map[string]string{
		"ORIGIN_VERIFY_ENABLED": "true",
		"PORT":                  "70000",
		"RATE_LIMIT_WRITE":      "0",
		"FLUSH_INTERVAL":        "10ms",
		"LOG_LEVEL":             "loud",
		"TRUSTED_PROXY_HOPS":    "-1",
	}))
	if err == nil {
		t.Fatal("want an error")
	}
	for _, want := range []string{
		"DATABASE_URL", "COGNITO_USER_POOL_ID", "COGNITO_CLIENT_ID", "ORIGIN_VERIFY_SECRET",
		"PORT", "RATE_LIMIT_WRITE", "FLUSH_INTERVAL", "LOG_LEVEL", "TRUSTED_PROXY_HOPS",
	} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("error does not mention %s: %v", want, err)
		}
	}
}
