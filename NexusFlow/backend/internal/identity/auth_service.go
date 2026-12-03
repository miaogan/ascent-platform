package identity

import (
	"context"
	"errors"
	"strings"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/revocation"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
	pb "github.com/nexusflow/nexusflow/backend/pb/vectorization/v1"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

// AuthConfig controls token issuance and self-registration.
type AuthConfig struct {
	// Secret is the legacy HS256 path used only by development/tests.
	Secret string
	// Signer enables the production RS256 path. When present it is the sole
	// token issuer and verifier for this service.
	Signer            *tenant.Signer
	AccessTTL         time.Duration
	RefreshTTL        time.Duration
	AllowSelfRegister bool
}

func (c AuthConfig) parseToken(raw, expected string) (tenant.TokenInfo, error) {
	if c.Signer != nil {
		return c.Signer.ParseTokenInfo(raw, expected)
	}
	return tenant.ParseTokenInfo(c.Secret, raw, expected)
}

func (c AuthConfig) issueToken(p tenant.Principal, ttl time.Duration) (string, error) {
	if c.Signer != nil {
		return c.Signer.IssueToken(p, ttl)
	}
	return tenant.IssueToken(c.Secret, p, ttl)
}

func (c AuthConfig) issueRefreshToken(p tenant.Principal, ttl time.Duration) (string, error) {
	if c.Signer != nil {
		return c.Signer.IssueRefreshToken(p, ttl)
	}
	return tenant.IssueRefreshToken(c.Secret, p, ttl)
}

func (c AuthConfig) accessTTL() time.Duration {
	if c.AccessTTL <= 0 {
		return 15 * time.Minute
	}
	return c.AccessTTL
}

func (c AuthConfig) refreshTTL() time.Duration {
	if c.RefreshTTL <= 0 {
		return 7 * 24 * time.Hour
	}
	return c.RefreshTTL
}

// AuthService implements the AuthService gRPC contract: register, login,
// token refresh, logout and token validation.
type AuthService struct {
	pb.UnimplementedAuthServiceServer
	store   Store
	cfg     AuthConfig
	revoked revocation.Blacklist
}

// AuthOption configures optional AuthService collaborators.
type AuthOption func(*AuthService)

// WithRevocationList attaches the token blacklist consulted on validate and
// refresh, and written on logout. Without it revocation checks are skipped.
func WithRevocationList(b revocation.Blacklist) AuthOption {
	return func(s *AuthService) { s.revoked = b }
}

func NewAuthService(store Store, cfg AuthConfig, opts ...AuthOption) *AuthService {
	s := &AuthService{store: store, cfg: cfg}
	for _, o := range opts {
		o(s)
	}
	return s
}

func (s *AuthService) Register(ctx context.Context, req *pb.RegisterRequest) (*pb.RegisterResponse, error) {
	if !s.cfg.AllowSelfRegister {
		return nil, status.Error(codes.PermissionDenied, ErrSelfRegisterOff.Error())
	}
	hash, err := HashPassword(req.GetPassword())
	if err != nil {
		return nil, status.Error(codes.Internal, err.Error())
	}
	u, err := s.store.CreateUser(ctx, User{
		TenantID:     req.GetTenantId(),
		Username:     req.GetUsername(),
		Email:        req.GetEmail(),
		PasswordHash: hash,
		Roles:        []string{RoleViewer},
	})
	if err != nil {
		return nil, toStatus(err)
	}
	return &pb.RegisterResponse{User: userToPB(u)}, nil
}

func (s *AuthService) Login(ctx context.Context, req *pb.LoginRequest) (*pb.LoginResponse, error) {
	u, ok, err := s.store.GetUserByUsername(ctx, req.GetTenantId(), req.GetUsername())
	if err != nil {
		return nil, toStatus(err)
	}
	if !ok || !VerifyPassword(u.PasswordHash, req.GetPassword()) {
		return nil, status.Error(codes.Unauthenticated, ErrInvalidCreds.Error())
	}
	if !u.Active() {
		return nil, status.Error(codes.PermissionDenied, ErrUserDisabled.Error())
	}
	return s.issue(ctx, u)
}

func (s *AuthService) Refresh(ctx context.Context, req *pb.RefreshRequest) (*pb.LoginResponse, error) {
	info, err := s.cfg.parseToken(req.GetRefreshToken(), tenant.TokenTypeRefresh)
	if err != nil {
		return nil, status.Error(codes.Unauthenticated, ErrInvalidToken.Error())
	}
	if err := requireActiveToken(ctx, s.revoked, info); err != nil {
		return nil, err
	}
	p := info.Principal
	u, ok, err := s.store.GetUser(ctx, p.TenantID, p.UserID)
	if err != nil {
		return nil, toStatus(err)
	}
	if !ok {
		return nil, status.Error(codes.Unauthenticated, ErrInvalidToken.Error())
	}
	if !u.Active() {
		return nil, status.Error(codes.PermissionDenied, ErrUserDisabled.Error())
	}
	// A password change (self-service or admin reset) bumps pwd_version, which
	// invalidates refresh tokens minted under the previous generation.
	if p.PwdVersion != u.PwdVersion {
		return nil, status.Error(codes.Unauthenticated, ErrInvalidToken.Error())
	}
	return s.issue(ctx, u)
}

// ChangePassword rotates the caller's password. The presented access token is
// revoked immediately and pwd_version is bumped so every other access/refresh
// token issued before this point stops working.
func (s *AuthService) ChangePassword(
	ctx context.Context, req *pb.ChangePasswordRequest,
) (*pb.ChangePasswordResponse, error) {
	info, err := s.cfg.parseToken(req.GetAccessToken(), tenant.TokenTypeAccess)
	if err != nil {
		return nil, status.Error(codes.Unauthenticated, ErrInvalidToken.Error())
	}
	if err := requireActiveToken(ctx, s.revoked, info); err != nil {
		return nil, err
	}
	u, ok, err := s.store.GetUser(ctx, info.Principal.TenantID, info.Principal.UserID)
	if err != nil {
		return nil, toStatus(err)
	}
	if !ok {
		return nil, status.Error(codes.Unauthenticated, ErrInvalidToken.Error())
	}
	if !u.Active() {
		return nil, status.Error(codes.PermissionDenied, ErrUserDisabled.Error())
	}
	if info.Principal.PwdVersion != u.PwdVersion {
		return nil, status.Error(codes.Unauthenticated, ErrInvalidToken.Error())
	}
	if !VerifyPassword(u.PasswordHash, req.GetOldPassword()) {
		return nil, status.Error(codes.InvalidArgument, ErrOldPassword.Error())
	}
	if len(req.GetNewPassword()) < 8 {
		return nil, status.Error(codes.InvalidArgument, ErrWeakPassword.Error())
	}
	hash, err := HashPassword(req.GetNewPassword())
	if err != nil {
		return nil, status.Error(codes.Internal, err.Error())
	}
	if _, err := s.store.UpdatePassword(
		ctx, u.TenantID, u.ID, hash, false,
	); err != nil {
		return nil, toStatus(err)
	}
	revokeToken(ctx, s.revoked, info)
	return &pb.ChangePasswordResponse{Success: true}, nil
}

// Logout revokes the presented refresh token until its natural expiry, so a
// stolen refresh token cannot mint new access tokens after logout. Access
// tokens are revoked by the gateway that received them. Tokens that fail to
// parse are ignored: logout stays idempotent.
func (s *AuthService) Logout(ctx context.Context, req *pb.LogoutRequest) (*pb.LogoutResponse, error) {
	if raw := strings.TrimSpace(req.GetRefreshToken()); raw != "" && s.revoked != nil {
		if info, err := s.cfg.parseToken(raw, tenant.TokenTypeRefresh); err == nil {
			revokeToken(ctx, s.revoked, info)
		}
	}
	return &pb.LogoutResponse{Success: true}, nil
}

// revokeToken records the token id for the remaining lifetime of the token.
// Failures are ignored so a blacklist outage never blocks logout.
func revokeToken(ctx context.Context, b revocation.Blacklist, info tenant.TokenInfo) {
	if b == nil || info.ID == "" {
		return
	}
	if ttl := time.Until(info.ExpiresAt); ttl > 0 {
		_ = b.Revoke(ctx, info.ID, ttl)
	}
}

// requireActiveToken fails closed when the revocation store cannot answer.
// Password issuance and rotation are credential operations, so an unavailable
// shared blacklist must return Unavailable instead of accepting a token that
// may already have been revoked.
func requireActiveToken(
	ctx context.Context, b revocation.Blacklist, info tenant.TokenInfo,
) error {
	revoked, err := revocation.CheckDetailed(ctx, b, info.ID)
	if err != nil {
		return status.Error(codes.Unavailable, "token revocation service unavailable")
	}
	if revoked {
		return status.Error(codes.Unauthenticated, ErrInvalidToken.Error())
	}
	return nil
}

func (s *AuthService) Validate(ctx context.Context, req *pb.ValidateRequest) (*pb.ValidateResponse, error) {
	info, err := s.cfg.parseToken(req.GetAccessToken(), tenant.TokenTypeAccess)
	if err != nil {
		return &pb.ValidateResponse{Valid: false}, nil
	}
	revoked, err := revocation.CheckDetailed(ctx, s.revoked, info.ID)
	if err != nil {
		return nil, status.Error(codes.Unavailable, "token revocation service unavailable")
	}
	if revoked {
		return &pb.ValidateResponse{Valid: false}, nil
	}
	p := info.Principal
	u, ok, err := s.store.GetUser(ctx, p.TenantID, p.UserID)
	if err != nil {
		return nil, toStatus(err)
	}
	if !ok || !u.Active() {
		return &pb.ValidateResponse{Valid: false}, nil
	}
	if info.Principal.PwdVersion != u.PwdVersion {
		return &pb.ValidateResponse{Valid: false}, nil
	}
	return &pb.ValidateResponse{Valid: true, User: userToPB(u)}, nil
}

// IssueSandboxToken is the only sandbox-signing path. The gateway verifies the
// caller and sends the already-resolved scope; private key material never
// leaves auth-service.
func (s *AuthService) IssueSandboxToken(
	_ context.Context, req *pb.IssueSandboxTokenRequest,
) (*pb.IssueSandboxTokenResponse, error) {
	ttl := time.Duration(req.GetTtlSeconds()) * time.Second
	if ttl <= 0 || ttl > 10*time.Minute {
		return nil, status.Error(codes.InvalidArgument, "ttl_seconds must be between 1 and 600")
	}
	principal := tenant.Principal{
		TenantID:           req.GetTenantId(),
		UserID:             req.GetUserId(),
		Roles:              req.GetRoles(),
		Departments:        req.GetDepartments(),
		Permissions:        req.GetPermissions(),
		PwdVersion:         int(req.GetPwdV()),
		MustChangePassword: req.GetMustChangePassword(),
		Email:              req.GetEmail(),
	}
	var (
		token string
		err   error
	)
	if s.cfg.Signer != nil {
		token, err = s.cfg.Signer.IssueSandboxToken(
			principal, req.GetKbIds(), req.GetTools(), ttl,
		)
	} else {
		token, err = tenant.IssueSandboxToken(
			s.cfg.Secret, principal, req.GetKbIds(), req.GetTools(), ttl,
		)
	}
	if err != nil {
		return nil, status.Error(codes.Internal, err.Error())
	}
	return &pb.IssueSandboxTokenResponse{
		Token: token, ExpiresIn: int64(ttl.Seconds()),
	}, nil
}

func (s *AuthService) issue(ctx context.Context, u User) (*pb.LoginResponse, error) {
	perms := s.permissionsFor(ctx, u.Roles)
	p := tenant.Principal{
		TenantID:           u.TenantID,
		UserID:             u.ID,
		Roles:              u.Roles,
		Departments:        u.Departments,
		Permissions:        perms,
		PwdVersion:         u.PwdVersion,
		MustChangePassword: u.MustChangePassword,
		Email:              u.Email,
	}
	access, err := s.cfg.issueToken(p, s.cfg.accessTTL())
	if err != nil {
		return nil, status.Error(codes.Internal, err.Error())
	}
	refresh, err := s.cfg.issueRefreshToken(p, s.cfg.refreshTTL())
	if err != nil {
		return nil, status.Error(codes.Internal, err.Error())
	}
	return &pb.LoginResponse{
		Tokens: &pb.TokenPair{
			AccessToken:  access,
			RefreshToken: refresh,
			ExpiresIn:    int64(s.cfg.accessTTL().Seconds()),
		},
		User:               userToPB(u),
		MustChangePassword: u.MustChangePassword,
	}, nil
}

func (s *AuthService) permissionsFor(ctx context.Context, roles []string) []string {
	defs := make([]Role, 0, len(roles))
	for _, name := range roles {
		if r, ok, _ := s.store.GetRole(ctx, name); ok {
			defs = append(defs, r)
		}
	}
	return ExpandPermissions(defs)
}

func userToPB(u User) *pb.UserInfo {
	return &pb.UserInfo{
		Id:          u.ID,
		TenantId:    u.TenantID,
		Username:    u.Username,
		Email:       u.Email,
		Roles:       u.Roles,
		Departments: u.Departments,
		Status:      u.Status,
		CreatedAt:   u.CreatedAt.Format(time.RFC3339),
		UpdatedAt:   u.UpdatedAt.Format(time.RFC3339),
	}
}

func roleToPB(r Role) *pb.RoleInfo {
	return &pb.RoleInfo{
		Name:        r.Name,
		Permissions: r.Permissions,
		Builtin:     r.Builtin,
		Description: r.Description,
	}
}

func tenantOf(ctx context.Context, fallback string) string {
	// Only trust an explicit x-tenant-id propagated by the gateway (derived from
	// a verified JWT). Otherwise honour the request field, then default.
	if md, ok := metadata.FromIncomingContext(ctx); ok {
		if vals := md.Get("x-tenant-id"); len(vals) > 0 && strings.TrimSpace(vals[0]) != "" {
			return vals[0]
		}
	}
	if t := strings.TrimSpace(fallback); t != "" {
		return t
	}
	return "default"
}

func toStatus(err error) error {
	switch {
	case errors.Is(err, ErrUserNotFound):
		return status.Error(codes.NotFound, err.Error())
	case errors.Is(err, ErrUserExists):
		return status.Error(codes.AlreadyExists, err.Error())
	case errors.Is(err, ErrRoleNotFound):
		return status.Error(codes.NotFound, err.Error())
	case errors.Is(err, ErrBuiltinRole):
		return status.Error(codes.FailedPrecondition, err.Error())
	case errors.Is(err, ErrInvalidCreds), errors.Is(err, ErrOldPassword),
		errors.Is(err, ErrWeakPassword), errors.Is(err, ErrKnowledgeBaseName):
		return status.Error(codes.InvalidArgument, err.Error())
	case errors.Is(err, ErrKnowledgeBaseNotFound):
		return status.Error(codes.NotFound, err.Error())
	case errors.Is(err, ErrKnowledgeBaseExists):
		return status.Error(codes.AlreadyExists, err.Error())
	case errors.Is(err, ErrDefaultKnowledgeBase):
		return status.Error(codes.FailedPrecondition, err.Error())
	default:
		return status.Error(codes.Internal, err.Error())
	}
}
