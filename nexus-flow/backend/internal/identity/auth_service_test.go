package identity

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/revocation"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
	pb "github.com/nexusflow/nexusflow/backend/pb/vectorization/v1"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

type unavailableBlacklist struct{}

func (unavailableBlacklist) Revoke(context.Context, string, time.Duration) error {
	return errors.New("redis unavailable")
}

func (unavailableBlacklist) Revoked(context.Context, string) (bool, error) {
	return false, errors.New("redis unavailable")
}

func (unavailableBlacklist) Close() error { return nil }

func newAuthSvc(t *testing.T, allowRegister bool) (*AuthService, *MemoryStore) {
	t.Helper()
	m := seededStore(t)
	return NewAuthService(m, AuthConfig{
		Secret:            "test-secret",
		AccessTTL:         5 * time.Minute,
		RefreshTTL:        24 * time.Hour,
		AllowSelfRegister: allowRegister,
	}), m
}

func TestAuthRegisterLoginRefresh(t *testing.T) {
	svc, _ := newAuthSvc(t, true)
	ctx := context.Background()

	reg, err := svc.Register(ctx, &pb.RegisterRequest{TenantId: "default", Username: "newbie", Password: "pw123456", Email: "n@ex.com"})
	if err != nil {
		t.Fatalf("register: %v", err)
	}
	if reg.User.Roles[0] != RoleViewer {
		t.Errorf("new user roles = %v, want viewer", reg.User.Roles)
	}

	login, err := svc.Login(ctx, &pb.LoginRequest{TenantId: "default", Username: "newbie", Password: "pw123456"})
	if err != nil {
		t.Fatalf("login: %v", err)
	}
	if login.Tokens.AccessToken == "" || login.Tokens.RefreshToken == "" || login.Tokens.ExpiresIn != 300 {
		t.Fatalf("bad token pair: %+v", login.Tokens)
	}

	// Access token parses as access with viewer permissions.
	p, err := tenant.ParseTypedToken("test-secret", login.Tokens.AccessToken, tenant.TokenTypeAccess)
	if err != nil {
		t.Fatalf("parse access: %v", err)
	}
	if !tenant.HasPermission(p, "search:use") || tenant.HasPermission(p, "user:write") {
		t.Errorf("viewer permissions wrong: %v", p.Permissions)
	}

	// Refresh mints a new pair.
	ref, err := svc.Refresh(ctx, &pb.RefreshRequest{RefreshToken: login.Tokens.RefreshToken})
	if err != nil {
		t.Fatalf("refresh: %v", err)
	}
	if ref.Tokens.AccessToken == "" {
		t.Error("refresh returned empty access token")
	}
}

func TestAuthServiceIssuesRS256WithConfiguredKid(t *testing.T) {
	privateKey, material, err := tenant.GenerateKeyMaterial()
	if err != nil {
		t.Fatalf("generate key: %v", err)
	}
	verifier, err := tenant.NewVerifier([]tenant.KeyMaterial{material})
	if err != nil {
		t.Fatalf("new verifier: %v", err)
	}
	signer, err := tenant.NewSigner(privateKey, material.KID, verifier)
	if err != nil {
		t.Fatalf("new signer: %v", err)
	}
	svc := NewAuthService(seededStore(t), AuthConfig{
		Signer:            signer,
		AccessTTL:         5 * time.Minute,
		RefreshTTL:        time.Hour,
		AllowSelfRegister: false,
	})
	login, err := svc.Login(context.Background(), &pb.LoginRequest{
		TenantId: "default", Username: "admin", Password: "admin123",
	})
	if err != nil {
		t.Fatalf("login: %v", err)
	}
	headerPart := strings.Split(login.Tokens.AccessToken, ".")[0]
	headerRaw, err := base64.RawURLEncoding.DecodeString(headerPart)
	if err != nil {
		t.Fatalf("decode header: %v", err)
	}
	var header map[string]any
	if err := json.Unmarshal(headerRaw, &header); err != nil {
		t.Fatalf("decode header JSON: %v", err)
	}
	if header["alg"] != "RS256" || header["kid"] != material.KID {
		t.Fatalf("unexpected JWT header: %+v", header)
	}
}

func TestAuthRejectsWrongPasswordAndDisabled(t *testing.T) {
	svc, m := newAuthSvc(t, true)
	ctx := context.Background()

	if _, err := svc.Register(ctx, &pb.RegisterRequest{TenantId: "default", Username: "u1", Password: "pw123456"}); err != nil {
		t.Fatalf("register: %v", err)
	}
	_, err := svc.Login(ctx, &pb.LoginRequest{TenantId: "default", Username: "u1", Password: "wrong"})
	if status.Code(err) != codes.Unauthenticated {
		t.Errorf("wrong password code = %v, want Unauthenticated", status.Code(err))
	}

	u, _, _ := m.GetUserByUsername(ctx, "default", "u1")
	if _, err := m.UpdateUser(ctx, User{TenantID: "default", ID: u.ID, Status: StatusDisabled}); err != nil {
		t.Fatalf("disable: %v", err)
	}
	_, err = svc.Login(ctx, &pb.LoginRequest{TenantId: "default", Username: "u1", Password: "pw123456"})
	if status.Code(err) != codes.PermissionDenied {
		t.Errorf("disabled login code = %v, want PermissionDenied", status.Code(err))
	}
}

func TestAuthSelfRegisterDisabled(t *testing.T) {
	svc, _ := newAuthSvc(t, false)
	_, err := svc.Register(context.Background(), &pb.RegisterRequest{TenantId: "default", Username: "x", Password: "pw123456"})
	if status.Code(err) != codes.PermissionDenied {
		t.Errorf("self-register off code = %v, want PermissionDenied", status.Code(err))
	}
}

func TestAuthValidateAndRefreshRejectsAccessToken(t *testing.T) {
	svc, _ := newAuthSvc(t, true)
	ctx := context.Background()
	login, err := svc.Login(ctx, &pb.LoginRequest{TenantId: "default", Username: "admin", Password: "admin123"})
	if err != nil {
		t.Fatalf("login admin: %v", err)
	}

	v, err := svc.Validate(ctx, &pb.ValidateRequest{AccessToken: login.Tokens.AccessToken})
	if err != nil || !v.Valid || v.User.Username != "admin" {
		t.Fatalf("validate: valid=%v err=%v", v.GetValid(), err)
	}

	// An access token must not be usable as a refresh token.
	if _, err := svc.Refresh(ctx, &pb.RefreshRequest{RefreshToken: login.Tokens.AccessToken}); status.Code(err) != codes.Unauthenticated {
		t.Errorf("access-as-refresh code = %v, want Unauthenticated", status.Code(err))
	}
}

func TestAuthLogoutRevokesRefreshToken(t *testing.T) {
	m := seededStore(t)
	bl := revocation.NewMemoryBlacklist()
	svc := NewAuthService(m, AuthConfig{
		Secret: "test-secret", AccessTTL: 5 * time.Minute, RefreshTTL: time.Hour,
	}, WithRevocationList(bl))
	ctx := context.Background()

	login, err := svc.Login(ctx, &pb.LoginRequest{TenantId: "default", Username: "admin", Password: "admin123"})
	if err != nil {
		t.Fatalf("login: %v", err)
	}
	if _, err := svc.Refresh(ctx, &pb.RefreshRequest{RefreshToken: login.Tokens.RefreshToken}); err != nil {
		t.Fatalf("refresh before logout: %v", err)
	}

	if _, err := svc.Logout(ctx, &pb.LogoutRequest{RefreshToken: login.Tokens.RefreshToken}); err != nil {
		t.Fatalf("logout: %v", err)
	}
	_, err = svc.Refresh(ctx, &pb.RefreshRequest{RefreshToken: login.Tokens.RefreshToken})
	if status.Code(err) != codes.Unauthenticated {
		t.Errorf("refresh after logout code = %v, want Unauthenticated", status.Code(err))
	}

	// Logout stays idempotent when the body is empty or unparsable.
	if _, err := svc.Logout(ctx, &pb.LogoutRequest{}); err != nil {
		t.Errorf("logout without token: %v", err)
	}
}

func TestAuthRefreshFailsClosedWhenRevocationUnavailable(t *testing.T) {
	m := seededStore(t)
	cfg := AuthConfig{
		Secret: "test-secret", AccessTTL: 5 * time.Minute, RefreshTTL: time.Hour,
	}
	issuer := NewAuthService(m, cfg)
	ctx := context.Background()
	login, err := issuer.Login(ctx, &pb.LoginRequest{
		TenantId: "default", Username: "admin", Password: "admin123",
	})
	if err != nil {
		t.Fatalf("login: %v", err)
	}

	svc := NewAuthService(m, cfg, WithRevocationList(unavailableBlacklist{}))
	if _, err := svc.Refresh(ctx, &pb.RefreshRequest{
		RefreshToken: login.Tokens.RefreshToken,
	}); status.Code(err) != codes.Unavailable {
		t.Fatalf("refresh during revocation outage code = %v, want Unavailable", status.Code(err))
	}
}

func TestAuthValidateFailsClosedWhenRevocationUnavailable(t *testing.T) {
	m := seededStore(t)
	cfg := AuthConfig{
		Secret: "test-secret", AccessTTL: 5 * time.Minute, RefreshTTL: time.Hour,
	}
	issuer := NewAuthService(m, cfg)
	ctx := context.Background()
	login, err := issuer.Login(ctx, &pb.LoginRequest{
		TenantId: "default", Username: "admin", Password: "admin123",
	})
	if err != nil {
		t.Fatalf("login: %v", err)
	}
	svc := NewAuthService(m, cfg, WithRevocationList(unavailableBlacklist{}))
	if _, err := svc.Validate(ctx, &pb.ValidateRequest{
		AccessToken: login.Tokens.AccessToken,
	}); status.Code(err) != codes.Unavailable {
		t.Fatalf("validate during revocation outage code = %v, want Unavailable", status.Code(err))
	}
}

func TestAuthRejectsTokensWithoutCurrentPwdVersion(t *testing.T) {
	m := seededStore(t)
	ctx := context.Background()
	svc := NewAuthService(m, AuthConfig{
		Secret: "test-secret", AccessTTL: 5 * time.Minute, RefreshTTL: time.Hour,
	})
	u, ok, err := m.GetUserByUsername(ctx, "default", "admin")
	if err != nil || !ok {
		t.Fatalf("load admin: ok=%v err=%v", ok, err)
	}
	principal := tenant.Principal{
		TenantID: "default", UserID: u.ID, Roles: []string{RoleAdmin},
		Permissions: []string{Wildcard}, PwdVersion: 0,
	}
	access, err := tenant.IssueToken("test-secret", principal, time.Minute)
	if err != nil {
		t.Fatalf("issue legacy access token: %v", err)
	}
	refresh, err := tenant.IssueRefreshToken("test-secret", principal, time.Hour)
	if err != nil {
		t.Fatalf("issue legacy refresh token: %v", err)
	}

	if valid, err := svc.Validate(ctx, &pb.ValidateRequest{AccessToken: access}); err != nil || valid.Valid {
		t.Fatalf("legacy access validate = valid:%v err:%v, want invalid", valid.GetValid(), err)
	}
	if _, err := svc.Refresh(ctx, &pb.RefreshRequest{RefreshToken: refresh}); status.Code(err) != codes.Unauthenticated {
		t.Fatalf("legacy refresh code = %v, want Unauthenticated", status.Code(err))
	}
}

func TestAuthValidateRejectsRevokedAccessToken(t *testing.T) {
	m := seededStore(t)
	bl := revocation.NewMemoryBlacklist()
	svc := NewAuthService(m, AuthConfig{
		Secret: "test-secret", AccessTTL: 5 * time.Minute, RefreshTTL: time.Hour,
	}, WithRevocationList(bl))
	ctx := context.Background()

	login, err := svc.Login(ctx, &pb.LoginRequest{TenantId: "default", Username: "admin", Password: "admin123"})
	if err != nil {
		t.Fatalf("login: %v", err)
	}
	info, err := tenant.ParseTokenInfo("test-secret", login.Tokens.AccessToken, tenant.TokenTypeAccess)
	if err != nil {
		t.Fatalf("parse access: %v", err)
	}
	if err := bl.Revoke(ctx, info.ID, time.Until(info.ExpiresAt)); err != nil {
		t.Fatalf("revoke: %v", err)
	}

	v, err := svc.Validate(ctx, &pb.ValidateRequest{AccessToken: login.Tokens.AccessToken})
	if err != nil {
		t.Fatalf("validate: %v", err)
	}
	if v.Valid {
		t.Error("revoked access token reported as valid")
	}
}

func TestChangePasswordBumpsVersionAndRevokesTokens(t *testing.T) {
	m := seededStore(t)
	bl := revocation.NewMemoryBlacklist()
	svc := NewAuthService(m, AuthConfig{
		Secret: "test-secret", AccessTTL: 5 * time.Minute, RefreshTTL: time.Hour,
	}, WithRevocationList(bl))
	ctx := context.Background()

	login, err := svc.Login(ctx, &pb.LoginRequest{TenantId: "default", Username: "admin", Password: "admin123"})
	if err != nil {
		t.Fatalf("login: %v", err)
	}
	if _, err := svc.ChangePassword(ctx, &pb.ChangePasswordRequest{
		AccessToken: login.Tokens.AccessToken, OldPassword: "wrong", NewPassword: "newpass123",
	}); status.Code(err) != codes.InvalidArgument {
		t.Errorf("wrong old password code = %v, want InvalidArgument", status.Code(err))
	}
	if _, err := svc.ChangePassword(ctx, &pb.ChangePasswordRequest{
		AccessToken: login.Tokens.AccessToken, OldPassword: "admin123", NewPassword: "newpass123",
	}); err != nil {
		t.Fatalf("change password: %v", err)
	}

	// The presented access token is revoked, and the old refresh token no
	// longer matches the stored pwd_version.
	if v, _ := svc.Validate(ctx, &pb.ValidateRequest{AccessToken: login.Tokens.AccessToken}); v.Valid {
		t.Error("old access token still valid after change")
	}
	if _, err := svc.Refresh(ctx, &pb.RefreshRequest{RefreshToken: login.Tokens.RefreshToken}); status.Code(err) != codes.Unauthenticated {
		t.Errorf("old refresh after change code = %v, want Unauthenticated", status.Code(err))
	}
	if _, err := svc.Login(ctx, &pb.LoginRequest{TenantId: "default", Username: "admin", Password: "admin123"}); status.Code(err) != codes.Unauthenticated {
		t.Errorf("old password login code = %v, want Unauthenticated", status.Code(err))
	}

	relogin, err := svc.Login(ctx, &pb.LoginRequest{TenantId: "default", Username: "admin", Password: "newpass123"})
	if err != nil {
		t.Fatalf("login with new password: %v", err)
	}
	info, err := tenant.ParseTokenInfo("test-secret", relogin.Tokens.AccessToken, tenant.TokenTypeAccess)
	if err != nil {
		t.Fatalf("parse new access: %v", err)
	}
	if info.PwdVersion != 2 {
		t.Errorf("pwd_v = %d, want 2", info.PwdVersion)
	}
}

func TestLoginCarriesMustChangePassword(t *testing.T) {
	svc, m := newAuthSvc(t, false)
	ctx := context.Background()

	hash, _ := HashPassword("temp12345")
	u, err := m.CreateUser(ctx, User{
		TenantID: "default", Username: "stu", Email: "stu@ex.com", PasswordHash: hash,
		Roles: []string{RoleStudent}, MustChangePassword: true,
	})
	if err != nil {
		t.Fatalf("create user: %v", err)
	}
	if _, err := m.UpdatePassword(ctx, "default", u.ID, hash, true); err != nil {
		t.Fatalf("mark must change: %v", err)
	}

	login, err := svc.Login(ctx, &pb.LoginRequest{TenantId: "default", Username: "stu", Password: "temp12345"})
	if err != nil {
		t.Fatalf("login must-change user: %v", err)
	}
	if !login.GetMustChangePassword() {
		t.Error("login response should flag must_change_password")
	}
	info, err := tenant.ParseTokenInfo("test-secret", login.Tokens.AccessToken, tenant.TokenTypeAccess)
	if err != nil {
		t.Fatalf("parse access: %v", err)
	}
	if !info.MustChangePassword {
		t.Error("access token should carry must_change_password")
	}
	if info.Email != "stu@ex.com" {
		t.Errorf("access token email = %q, want stu@ex.com", info.Email)
	}
	if !tenant.HasPermission(info.Principal, "search:use") ||
		tenant.HasPermission(info.Principal, "sandbox:execute") {
		t.Errorf("student permissions wrong: %v", info.Permissions)
	}
}

func TestAdminPermissionsAreWildcard(t *testing.T) {
	svc, _ := newAuthSvc(t, true)
	login, err := svc.Login(context.Background(), &pb.LoginRequest{TenantId: "default", Username: "admin", Password: "admin123"})
	if err != nil {
		t.Fatalf("login: %v", err)
	}
	p, err := tenant.ParseTypedToken("test-secret", login.Tokens.AccessToken, tenant.TokenTypeAccess)
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if !tenant.HasPermission(p, "user:write") || !tenant.HasPermission(p, "anything:else") {
		t.Errorf("admin should hold wildcard, got %v", p.Permissions)
	}
}
