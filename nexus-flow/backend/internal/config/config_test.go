package config

import (
	"strings"
	"testing"
)

// clearAuthEnv removes every variable that participates in the stage-1 security
// defaults so assertions do not depend on the developer's shell.
func clearAuthEnv(t *testing.T) {
	t.Helper()
	for _, key := range []string{
		"APP_ENV",
		"JWT_SECRET",
		"JWT_PUBLIC_KEYS_FILE",
		"JWT_PRIVATE_KEY_FILE",
		"JWT_ACTIVE_KID",
		"ALLOW_ANONYMOUS",
		"ALLOW_SELF_REGISTER",
		"TOKEN_BLACKLIST_DRIVER",
		"REDIS_ADDR",
		"RATE_LIMIT_DRIVER",
		"SEED_ADMIN_PASSWORD",
	} {
		t.Setenv(key, "")
	}
}

func hardenedProd() Config {
	return Config{
		Env:                  "prod",
		JWTSecret:            "",
		JWTPublicKeysFile:    "/run/secrets/jwt_public_keys.json",
		JWTActiveKID:         "active-2026-12",
		AllowAnonymous:       false,
		AllowSelfRegister:    false,
		TokenBlacklistDriver: "redis",
		RedisAddr:            "redis:6379",
		RateLimitDriver:      "redis",
		SeedAdminPassword:    "production-admin-password",
	}
}

func TestDefaultsAreSecure(t *testing.T) {
	clearAuthEnv(t)

	cfg := Load()
	if cfg.AllowAnonymous {
		t.Fatal("ALLOW_ANONYMOUS should default to false")
	}
	if cfg.AllowSelfRegister {
		t.Fatal("ALLOW_SELF_REGISTER should default to false")
	}
	if cfg.TokenBlacklistDriver != "redis" {
		t.Fatalf("TOKEN_BLACKLIST_DRIVER default = %q, want redis", cfg.TokenBlacklistDriver)
	}
	if cfg.RateLimitDriver != "redis" {
		t.Fatalf("RATE_LIMIT_DRIVER default = %q, want redis", cfg.RateLimitDriver)
	}
}

func TestValidateKeepsDevelopmentPermissive(t *testing.T) {
	cfg := hardenedProd()
	cfg.Env = "dev"
	cfg.JWTSecret = devJWTSecret
	cfg.AllowAnonymous = true
	cfg.AllowSelfRegister = true
	cfg.RedisAddr = "127.0.0.1:6379"

	if err := cfg.Validate(); err != nil {
		t.Fatalf("development must not be validated: %v", err)
	}
}

func TestValidateAcceptsHardenedProduction(t *testing.T) {
	if err := hardenedProd().Validate(); err != nil {
		t.Fatalf("hardened production config rejected: %v", err)
	}
}

func TestValidateRejectsUnsafeProduction(t *testing.T) {
	cases := []struct {
		name   string
		mutate func(*Config)
		want   string
	}{
		{"empty public key file", func(c *Config) { c.JWTPublicKeysFile = "" }, "JWT_PUBLIC_KEYS_FILE"},
		{"empty active kid", func(c *Config) { c.JWTActiveKID = "" }, "JWT_ACTIVE_KID"},
		{"shared secret", func(c *Config) { c.JWTSecret = "shared" }, "JWT_SECRET"},
		{"anonymous", func(c *Config) { c.AllowAnonymous = true }, "ALLOW_ANONYMOUS"},
		{"self register", func(c *Config) { c.AllowSelfRegister = true }, "ALLOW_SELF_REGISTER"},
		{"loopback redis", func(c *Config) { c.RedisAddr = "127.0.0.1:6379" }, "REDIS_ADDR"},
		{"local rate limiter", func(c *Config) { c.RateLimitDriver = "memory" }, "RATE_LIMIT_DRIVER"},
		{"empty seed password", func(c *Config) { c.SeedAdminPassword = "" }, "SEED_ADMIN_PASSWORD"},
		{"default seed password", func(c *Config) {
			c.SeedAdminPassword = devSeedAdminPassword
		}, "SEED_ADMIN_PASSWORD"},
		{"placeholder seed password", func(c *Config) {
			c.SeedAdminPassword = "CHANGE_ME_ADMIN_PASSWORD"
		}, "SEED_ADMIN_PASSWORD"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			cfg := hardenedProd()
			tc.mutate(&cfg)
			err := cfg.Validate()
			if err == nil {
				t.Fatalf("expected a production error mentioning %s", tc.want)
			}
			if !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("error %q does not mention %s", err, tc.want)
			}
		})
	}
}

func TestIsProdAcceptsAliases(t *testing.T) {
	for _, env := range []string{"prod", "PROD", " Production "} {
		if !(Config{Env: env}).IsProd() {
			t.Fatalf("%q should be treated as production", env)
		}
	}
	for _, env := range []string{"", "dev", "staging"} {
		if (Config{Env: env}).IsProd() {
			t.Fatalf("%q should not be treated as production", env)
		}
	}
}

func TestSpeechProviderEndpointsAreIndependent(t *testing.T) {
	t.Setenv("SPEECH_PROVIDER_BASE_URL", "")
	t.Setenv("SPEECH_PROVIDER_API_KEY", "")
	t.Setenv("SPEECH_ASR_BASE_URL", "http://whisper:9900/v1")
	t.Setenv("SPEECH_ASR_API_KEY", "asr-key")
	t.Setenv("SPEECH_TTS_BASE_URL", "http://kokoro:9881/v1")
	t.Setenv("SPEECH_TTS_API_KEY", "tts-key")

	cfg := Load()
	if cfg.SpeechASRBaseURL != "http://whisper:9900/v1" ||
		cfg.SpeechASRAPIKey != "asr-key" ||
		cfg.SpeechTTSBaseURL != "http://kokoro:9881/v1" ||
		cfg.SpeechTTSAPIKey != "tts-key" {
		t.Fatalf("split speech config = ASR(%q,%q) TTS(%q,%q)",
			cfg.SpeechASRBaseURL, cfg.SpeechASRAPIKey,
			cfg.SpeechTTSBaseURL, cfg.SpeechTTSAPIKey)
	}
}

func TestSpeechProviderLegacyEndpointIsExplicitCompatibilityFallback(t *testing.T) {
	t.Setenv("SPEECH_PROVIDER_BASE_URL", "http://legacy:9000/v1")
	t.Setenv("SPEECH_PROVIDER_API_KEY", "legacy-key")
	t.Setenv("SPEECH_ASR_BASE_URL", "")
	t.Setenv("SPEECH_ASR_API_KEY", "")
	t.Setenv("SPEECH_TTS_BASE_URL", "http://kokoro:9881/v1")
	t.Setenv("SPEECH_TTS_API_KEY", "tts-key")

	cfg := Load()
	if cfg.SpeechASRBaseURL != "http://legacy:9000/v1" ||
		cfg.SpeechASRAPIKey != "legacy-key" {
		t.Fatalf("ASR legacy fallback = (%q,%q)", cfg.SpeechASRBaseURL, cfg.SpeechASRAPIKey)
	}
	if cfg.SpeechTTSBaseURL != "http://kokoro:9881/v1" ||
		cfg.SpeechTTSAPIKey != "tts-key" {
		t.Fatalf("TTS override = (%q,%q)", cfg.SpeechTTSBaseURL, cfg.SpeechTTSAPIKey)
	}
}

func TestSpeechProviderLegacyKeyIsNotSentToAnOverriddenEndpoint(t *testing.T) {
	t.Setenv("SPEECH_PROVIDER_BASE_URL", "http://legacy:9000/v1")
	t.Setenv("SPEECH_PROVIDER_API_KEY", "legacy-key")
	t.Setenv("SPEECH_ASR_BASE_URL", "http://local-whisper:9900/v1")
	t.Setenv("SPEECH_ASR_API_KEY", "")

	cfg := Load()
	if cfg.SpeechASRAPIKey != "" {
		t.Fatalf("ASR inherited legacy credential for a different endpoint: %q", cfg.SpeechASRAPIKey)
	}
}
