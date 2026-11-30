// Package config holds the Interactions service settings, read from environment variables.
//
// The same image runs locally and on ECS; only the environment differs: locally
// DATABASE_URL points at the Compose Postgres and Redis has no TLS; on ECS the database
// URLs point at the RDS Proxy endpoints (sslmode=require) and Redis uses TLS.
package config

import (
	"errors"
	"fmt"
	"log/slog"
	"time"

	libconfig "github.com/MyCilinder/MyCilinder-Backend/libs/go/config"
)

// Config is the full service configuration.
type Config struct {
	Port            int
	LogLevel        slog.Level
	ShutdownTimeout time.Duration

	// OriginVerifyEnabled turns on the X-Origin-Verify check. Off for local development.
	OriginVerifyEnabled bool
	OriginVerifySecret  string

	// DatabaseURL is the writer (RDS Proxy read/write endpoint in AWS). DatabaseReaderURL
	// is the read-only endpoint; it defaults to DatabaseURL, which is also the fallback
	// when the reader is unavailable.
	DatabaseURL       string
	DatabaseReaderURL string

	RedisAddr     string
	RedisPassword string
	RedisTLS      bool

	CognitoRegion     string
	CognitoUserPoolID string
	CognitoClientID   string
	// OperatorsGroup is the cognito:groups value required on /ops routes.
	OperatorsGroup string

	// TrustedProxyHops is the number of trusted proxies in front of the service when
	// reading X-Forwarded-For (0 locally). See ratelimit.ClientIP.
	TrustedProxyHops int

	// Per-user rate limits (SEC-09): requests per window for each class.
	ReadLimit   int
	WriteLimit  int
	LimitWindow time.Duration

	// JobsEnabled starts the counter flush and the reconcile job. Every task may run
	// them; an advisory lock keeps one run at a time.
	JobsEnabled       bool
	FlushInterval     time.Duration
	ReconcileInterval time.Duration
}

// Load reads the configuration and returns every problem at once.
func Load(env *libconfig.Loader) (Config, error) {
	cfg := Config{
		Port:                env.Int("PORT", 8000),
		ShutdownTimeout:     env.Duration("SHUTDOWN_TIMEOUT", 20*time.Second),
		OriginVerifyEnabled: env.Bool("ORIGIN_VERIFY_ENABLED", false),
		DatabaseURL:         env.Required("DATABASE_URL"),
		RedisAddr:           env.String("REDIS_ADDR", "127.0.0.1:6379"),
		RedisPassword:       env.String("REDIS_PASSWORD", ""),
		RedisTLS:            env.Bool("REDIS_TLS", false),
		CognitoRegion:       env.String("COGNITO_REGION", "us-east-1"),
		CognitoUserPoolID:   env.Required("COGNITO_USER_POOL_ID"),
		CognitoClientID:     env.Required("COGNITO_CLIENT_ID"),
		OperatorsGroup:      env.String("OPERATORS_GROUP", "operators"),
		TrustedProxyHops:    env.Int("TRUSTED_PROXY_HOPS", 0),
		ReadLimit:           env.Int("RATE_LIMIT_READ", 100),
		WriteLimit:          env.Int("RATE_LIMIT_WRITE", 20),
		LimitWindow:         env.Duration("RATE_LIMIT_WINDOW", time.Minute),
		JobsEnabled:         env.Bool("JOBS_ENABLED", true),
		FlushInterval:       env.Duration("FLUSH_INTERVAL", 5*time.Second),
		ReconcileInterval:   env.Duration("RECONCILE_INTERVAL", time.Hour),
	}
	cfg.DatabaseReaderURL = env.String("DATABASE_READER_URL", cfg.DatabaseURL)
	if cfg.OriginVerifyEnabled {
		cfg.OriginVerifySecret = env.Required("ORIGIN_VERIFY_SECRET")
	}

	var errs []error
	level := env.String("LOG_LEVEL", "info")
	if err := cfg.LogLevel.UnmarshalText([]byte(level)); err != nil {
		errs = append(errs, fmt.Errorf("LOG_LEVEL: must be debug, info, warn, or error, got %q", level))
	}
	if cfg.Port < 1 || cfg.Port > 65535 {
		errs = append(errs, fmt.Errorf("PORT: must be between 1 and 65535, got %d", cfg.Port))
	}
	if cfg.TrustedProxyHops < 0 {
		errs = append(errs, fmt.Errorf("TRUSTED_PROXY_HOPS: must be 0 or more, got %d", cfg.TrustedProxyHops))
	}
	for name, n := range map[string]int{"RATE_LIMIT_READ": cfg.ReadLimit, "RATE_LIMIT_WRITE": cfg.WriteLimit} {
		if n < 1 {
			errs = append(errs, fmt.Errorf("%s: must be at least 1, got %d", name, n))
		}
	}
	for name, d := range map[string]time.Duration{
		"RATE_LIMIT_WINDOW":  cfg.LimitWindow,
		"FLUSH_INTERVAL":     cfg.FlushInterval,
		"RECONCILE_INTERVAL": cfg.ReconcileInterval,
	} {
		if d < time.Second {
			errs = append(errs, fmt.Errorf("%s: must be at least 1s, got %s", name, d))
		}
	}
	return cfg, errors.Join(append([]error{env.Err()}, errs...)...)
}
