package main

import (
	"context"
	"os"
	"os/signal"
	"syscall"

	"github.com/nexusflow/nexusflow/backend/internal/config"
	"github.com/nexusflow/nexusflow/backend/internal/identity"
	"github.com/nexusflow/nexusflow/backend/internal/platform/grpcserver"
	"github.com/nexusflow/nexusflow/backend/internal/platform/log"
	"github.com/nexusflow/nexusflow/backend/internal/platform/metrics"
	"github.com/nexusflow/nexusflow/backend/internal/revocation"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
	pb "github.com/nexusflow/nexusflow/backend/pb/vectorization/v1"
	"google.golang.org/grpc"
)

// auth-service issues and validates JWTs, and handles register/login/refresh.
func main() {
	cfg := config.MustLoad()
	logger := log.New("auth-service")
	verifier, err := tenant.LoadVerifierFile(cfg.JWTPublicKeysFile)
	if err != nil {
		logger.Error("load JWT public keys", "error", err)
		os.Exit(1)
	}
	signer, err := tenant.LoadSigner(cfg.JWTPrivateKeyFile, cfg.JWTActiveKID, verifier)
	if err != nil {
		logger.Error("load JWT signing key", "error", err)
		os.Exit(1)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	store, err := identity.NewStore(cfg.IdentityDriver, cfg.RedisAddr, cfg.IdentityDatabaseURL)
	if err != nil {
		logger.Error("init identity store", "error", err)
		os.Exit(1)
	}

	blacklist, err := revocation.New(cfg.TokenBlacklistDriver, cfg.RedisAddr)
	if err != nil {
		if cfg.IsProd() {
			logger.Error("token blacklist backend unavailable", "error", err)
			os.Exit(1)
		}
		logger.Warn("token blacklist backend unavailable, falling back to memory", "error", err)
	}
	defer blacklist.Close()
	if err := store.Seed(identity.SeedOptions{
		TenantID:      cfg.SeedTenantID,
		AdminUsername: cfg.SeedAdminUsername,
		AdminPassword: cfg.SeedAdminPassword,
	}); err != nil {
		logger.Error("seed identity store", "error", err)
		os.Exit(1)
	}

	svc := identity.NewAuthService(store, identity.AuthConfig{
		Secret:            cfg.JWTSecret,
		Signer:            signer,
		AccessTTL:         cfg.AccessTokenTTL,
		RefreshTTL:        cfg.RefreshTokenTTL,
		AllowSelfRegister: cfg.AllowSelfRegister,
	}, identity.WithRevocationList(blacklist))

	go func() {
		if err := metrics.Serve(ctx, cfg.MetricsAddr, logger); err != nil {
			logger.Warn("metrics server stopped", "error", err)
		}
	}()

	if err := grpcserver.Serve(ctx, cfg.AuthGRPCAddr, func(s *grpc.Server) {
		pb.RegisterAuthServiceServer(s, svc)
	}, logger); err != nil {
		logger.Error("auth service stopped", "error", err)
		os.Exit(1)
	}
}
