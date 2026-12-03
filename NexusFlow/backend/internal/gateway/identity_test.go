package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/identity"
	"github.com/nexusflow/nexusflow/backend/internal/platform/log"
	"github.com/nexusflow/nexusflow/backend/internal/revocation"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
	pb "github.com/nexusflow/nexusflow/backend/pb/vectorization/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/test/bufconn"
)

type failingBlacklist struct {
	*revocation.MemoryBlacklist
}

func (failingBlacklist) Revoked(context.Context, string) (bool, error) {
	return false, errors.New("redis unavailable")
}

// newIdentityGateway wires a Gateway to real Auth/User gRPC services running
// over an in-memory bufconn listener, so routing, JWT auth and RBAC are all
// exercised end to end.
func newIdentityGateway(t *testing.T) *Gateway {
	t.Helper()

	store := identity.NewMemoryStore()
	if err := store.Seed(identity.SeedOptions{TenantID: "default", AdminUsername: "admin", AdminPassword: "admin123"}); err != nil {
		t.Fatalf("seed store: %v", err)
	}

	lis := bufconn.Listen(1 << 20)
	srv := grpc.NewServer()
	blacklist := revocation.NewMemoryBlacklist()
	pb.RegisterAuthServiceServer(srv, identity.NewAuthService(store, identity.AuthConfig{
		Secret: "test-secret", AccessTTL: 5 * time.Minute, RefreshTTL: time.Hour, AllowSelfRegister: true,
	}, identity.WithRevocationList(blacklist)))
	pb.RegisterUserServiceServer(srv, identity.NewUserService(store))
	pb.RegisterKnowledgeBaseServiceServer(srv, identity.NewKnowledgeBaseService(store))
	go func() { _ = srv.Serve(lis) }()
	t.Cleanup(srv.Stop)

	dialer := func(ctx context.Context, _ string) (net.Conn, error) { return lis.DialContext(ctx) }
	conn, err := grpc.NewClient("passthrough:///bufnet",
		grpc.WithContextDialer(dialer),
		grpc.WithTransportCredentials(insecure.NewCredentials()),
	)
	if err != nil {
		t.Fatalf("dial bufconn: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })

	return New(nil, nil, nil, nil, log.New("gateway-test"), "test-secret", true,
		WithIdentity(pb.NewAuthServiceClient(conn), pb.NewUserServiceClient(conn)),
		WithKnowledgeBases(pb.NewKnowledgeBaseServiceClient(conn)),
		WithTokenBlacklist(blacklist),
	)
}

func call(t *testing.T, h http.Handler, method, path, token string, body any) *httptest.ResponseRecorder {
	t.Helper()
	var rdr io.Reader
	if body != nil {
		b, _ := json.Marshal(body)
		rdr = bytes.NewReader(b)
	}
	req := httptest.NewRequest(method, path, rdr)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, req)
	return w
}

func loginToken(t *testing.T, h http.Handler, username, password string) string {
	t.Helper()
	w := call(t, h, http.MethodPost, "/v1/auth/login", "", map[string]string{"username": username, "password": password})
	if w.Code != http.StatusOK {
		t.Fatalf("login %s: status=%d body=%s", username, w.Code, w.Body.String())
	}
	var resp struct {
		AccessToken string `json:"access_token"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &resp); err != nil || resp.AccessToken == "" {
		t.Fatalf("login response missing token: %v %s", err, w.Body.String())
	}
	return resp.AccessToken
}

func TestIdentityAnonymousCannotManageUsers(t *testing.T) {
	h := newIdentityGateway(t).Router()
	if w := call(t, h, http.MethodGet, "/v1/users", "", nil); w.Code != http.StatusForbidden {
		t.Errorf("anonymous GET /v1/users = %d, want 403", w.Code)
	}
}

func TestIdentityLogoutRevokesAccessToken(t *testing.T) {
	h := newIdentityGateway(t).Router()
	token := loginToken(t, h, "admin", "admin123")

	if w := call(t, h, http.MethodGet, "/v1/me", token, nil); w.Code != http.StatusOK {
		t.Fatalf("me before logout: %d %s", w.Code, w.Body.String())
	}
	if w := call(t, h, http.MethodPost, "/v1/auth/logout", token, nil); w.Code != http.StatusOK {
		t.Fatalf("logout: %d %s", w.Code, w.Body.String())
	}
	// The same access token must be rejected once it is on the blacklist.
	if w := call(t, h, http.MethodGet, "/v1/me", token, nil); w.Code != http.StatusUnauthorized {
		t.Errorf("me after logout = %d, want 401", w.Code)
	}
}

func TestIdentityLogoutRevokesRS256AccessToken(t *testing.T) {
	store := identity.NewMemoryStore()
	if err := store.Seed(identity.SeedOptions{
		TenantID: "default", AdminUsername: "admin", AdminPassword: "admin123",
	}); err != nil {
		t.Fatalf("seed store: %v", err)
	}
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

	lis := bufconn.Listen(1 << 20)
	srv := grpc.NewServer()
	blacklist := revocation.NewMemoryBlacklist()
	pb.RegisterAuthServiceServer(srv, identity.NewAuthService(store, identity.AuthConfig{
		Signer: signer, AccessTTL: 5 * time.Minute, RefreshTTL: time.Hour,
		AllowSelfRegister: true,
	}, identity.WithRevocationList(blacklist)))
	pb.RegisterUserServiceServer(srv, identity.NewUserService(store))
	go func() { _ = srv.Serve(lis) }()
	t.Cleanup(srv.Stop)

	conn, err := grpc.NewClient(
		"passthrough:///bufnet",
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) {
			return lis.DialContext(ctx)
		}),
		grpc.WithTransportCredentials(insecure.NewCredentials()),
	)
	if err != nil {
		t.Fatalf("dial bufconn: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })

	h := New(nil, nil, nil, nil, log.New("gateway-rs256-test"), "", true,
		WithIdentity(pb.NewAuthServiceClient(conn), pb.NewUserServiceClient(conn)),
		WithTokenBlacklist(blacklist),
		WithTokenVerifier(verifier),
	).Router()
	token := loginToken(t, h, "admin", "admin123")
	if w := call(t, h, http.MethodGet, "/v1/me", token, nil); w.Code != http.StatusOK {
		t.Fatalf("me before logout: %d %s", w.Code, w.Body.String())
	}
	if w := call(t, h, http.MethodPost, "/v1/auth/logout", token, nil); w.Code != http.StatusOK {
		t.Fatalf("logout: %d %s", w.Code, w.Body.String())
	}
	if w := call(t, h, http.MethodGet, "/v1/me", token, nil); w.Code != http.StatusUnauthorized {
		t.Errorf("RS256 access token after logout = %d, want 401", w.Code)
	}
}

func TestIdentityRejectsTokenWithoutCurrentPwdVersion(t *testing.T) {
	h := newIdentityGateway(t).Router()
	admin := loginToken(t, h, "admin", "admin123")
	w := call(t, h, http.MethodGet, "/v1/me", admin, nil)
	if w.Code != http.StatusOK {
		t.Fatalf("me: %d %s", w.Code, w.Body.String())
	}
	var me struct {
		UserID string `json:"user_id"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &me); err != nil || me.UserID == "" {
		t.Fatalf("decode me: %v %s", err, w.Body.String())
	}
	legacy, err := tenant.IssueToken("test-secret", tenant.Principal{
		TenantID: "default", UserID: me.UserID, Roles: []string{"admin"},
		Permissions: []string{identity.Wildcard}, PwdVersion: 0,
	}, 5*time.Minute)
	if err != nil {
		t.Fatalf("issue legacy token: %v", err)
	}
	if w := call(t, h, http.MethodGet, "/v1/me", legacy, nil); w.Code != http.StatusUnauthorized {
		t.Fatalf("legacy pwd token = %d, want 401: %s", w.Code, w.Body.String())
	}
}

func TestRevocationOutageFailsClosedForEveryProtectedRequest(t *testing.T) {
	g := newIdentityGateway(t)
	h := g.Router()
	admin := loginToken(t, h, "admin", "admin123")

	w := call(t, h, http.MethodPost, "/v1/users", admin, map[string]any{
		"username": "stu", "password": "student123", "roles": []string{"student"},
	})
	if w.Code != http.StatusOK {
		t.Fatalf("create student: %d %s", w.Code, w.Body.String())
	}
	student := loginToken(t, h, "stu", "student123")
	g.blacklist = failingBlacklist{MemoryBlacklist: revocation.NewMemoryBlacklist()}
	h = g.Router()

	if w := call(t, h, http.MethodGet, "/v1/me", student, nil); w.Code != http.StatusServiceUnavailable {
		t.Fatalf("student read during revocation outage = %d, want 503: %s", w.Code, w.Body.String())
	}
	if w := call(t, h, http.MethodPost, "/v1/files", student, nil); w.Code != http.StatusServiceUnavailable {
		t.Fatalf("student write during revocation outage = %d, want 503: %s", w.Code, w.Body.String())
	}
	if w := call(t, h, http.MethodGet, "/v1/users", admin, nil); w.Code != http.StatusServiceUnavailable {
		t.Fatalf("admin read during revocation outage = %d, want 503: %s", w.Code, w.Body.String())
	}
}

func TestIdentityAdminLoginAndUserCRUD(t *testing.T) {
	h := newIdentityGateway(t).Router()
	admin := loginToken(t, h, "admin", "admin123")

	// /v1/me carries the profile from user-service.
	w := call(t, h, http.MethodGet, "/v1/me", admin, nil)
	if w.Code != http.StatusOK {
		t.Fatalf("me: %d %s", w.Code, w.Body.String())
	}
	var me struct {
		Username string   `json:"username"`
		Roles    []string `json:"roles"`
	}
	_ = json.Unmarshal(w.Body.Bytes(), &me)
	if me.Username != "admin" || len(me.Roles) == 0 || me.Roles[0] != "admin" {
		t.Errorf("me = %+v, want username=admin role=admin", me)
	}

	// Create an editor user.
	w = call(t, h, http.MethodPost, "/v1/users", admin, map[string]any{
		"username": "bob", "password": "bob12345", "roles": []string{"editor"},
	})
	if w.Code != http.StatusOK {
		t.Fatalf("create user: %d %s", w.Code, w.Body.String())
	}

	// List reflects admin + bob.
	w = call(t, h, http.MethodGet, "/v1/users", admin, nil)
	var list struct {
		Total int `json:"total"`
	}
	_ = json.Unmarshal(w.Body.Bytes(), &list)
	if list.Total != 2 {
		t.Errorf("user total = %d, want 2", list.Total)
	}

	// Roles endpoint returns the four built-ins.
	w = call(t, h, http.MethodGet, "/v1/roles", admin, nil)
	var roles struct {
		Roles []struct {
			Name string `json:"name"`
		} `json:"roles"`
	}
	_ = json.Unmarshal(w.Body.Bytes(), &roles)
	if len(roles.Roles) != 4 {
		t.Errorf("roles = %d, want 4", len(roles.Roles))
	}
}

func TestForcedPasswordChangeAndChangePassword(t *testing.T) {
	h := newIdentityGateway(t).Router()
	admin := loginToken(t, h, "admin", "admin123")

	w := call(t, h, http.MethodPost, "/v1/users", admin, map[string]any{
		"username": "stu", "password": "temp12345", "roles": []string{"student"},
	})
	if w.Code != http.StatusOK {
		t.Fatalf("create student: %d %s", w.Code, w.Body.String())
	}
	var created struct {
		User struct {
			ID string `json:"id"`
		} `json:"user"`
	}
	_ = json.Unmarshal(w.Body.Bytes(), &created)
	if created.User.ID == "" {
		t.Fatalf("create student response missing id: %s", w.Body.String())
	}

	// Admin reset issues a temporary password and forces a change.
	w = call(t, h, http.MethodPatch, "/v1/users/"+created.User.ID, admin, map[string]any{
		"password": "temp12345",
	})
	if w.Code != http.StatusOK {
		t.Fatalf("admin reset: %d %s", w.Code, w.Body.String())
	}

	stu := loginToken(t, h, "stu", "temp12345")
	if w := call(t, h, http.MethodGet, "/v1/me", stu, nil); w.Code != http.StatusOK {
		t.Fatalf("me while must-change: %d %s", w.Code, w.Body.String())
	}
	w = call(t, h, http.MethodPost, "/v1/files", stu, nil)
	if w.Code != http.StatusForbidden {
		t.Fatalf("business route while must-change = %d, want 403: %s", w.Code, w.Body.String())
	}
	var blocked struct {
		Error string `json:"error"`
	}
	_ = json.Unmarshal(w.Body.Bytes(), &blocked)
	if blocked.Error != "PASSWORD_CHANGE_REQUIRED" {
		t.Errorf("error = %q, want PASSWORD_CHANGE_REQUIRED", blocked.Error)
	}

	w = call(t, h, http.MethodPost, "/v1/auth/change-password", stu, map[string]string{
		"old_password": "temp12345", "new_password": "fresh12345",
	})
	if w.Code != http.StatusNoContent {
		t.Fatalf("change password: %d %s", w.Code, w.Body.String())
	}
	if w := call(t, h, http.MethodGet, "/v1/me", stu, nil); w.Code != http.StatusUnauthorized {
		t.Errorf("old token after change = %d, want 401", w.Code)
	}
	loginToken(t, h, "stu", "fresh12345")
}

func TestKnowledgeBaseCRUDAndPermissions(t *testing.T) {
	h := newIdentityGateway(t).Router()
	admin := loginToken(t, h, "admin", "admin123")

	w := call(t, h, http.MethodGet, "/v1/knowledge-bases", admin, nil)
	if w.Code != http.StatusOK {
		t.Fatalf("list default: %d %s", w.Code, w.Body.String())
	}
	var list struct {
		Items []struct {
			ID   string `json:"id"`
			Name string `json:"name"`
		} `json:"knowledge_bases"`
	}
	unmarshalErr := json.Unmarshal(w.Body.Bytes(), &list)
	ids := map[string]bool{}
	for _, item := range list.Items {
		ids[item.ID] = true
	}
	// Admin sees the default KB plus the two seeded system libraries.
	if unmarshalErr != nil || len(list.Items) != 3 ||
		!ids[identity.DefaultKnowledgeBaseID] ||
		!ids[identity.SystemKnowledgeBaseTutorials] ||
		!ids[identity.SystemKnowledgeBaseQuestions] {
		t.Fatalf("default list=%+v err=%v", list, unmarshalErr)
	}

	w = call(t, h, http.MethodPost, "/v1/knowledge-bases", admin, map[string]string{"name": "项目资料", "description": "旧"})
	if w.Code != http.StatusOK {
		t.Fatalf("create: %d %s", w.Code, w.Body.String())
	}
	var created struct {
		KB struct {
			ID string `json:"id"`
		} `json:"knowledge_base"`
	}
	_ = json.Unmarshal(w.Body.Bytes(), &created)
	if created.KB.ID == "" {
		t.Fatal("create returned empty knowledge base id")
	}
	w = call(t, h, http.MethodPatch, "/v1/knowledge-bases/"+created.KB.ID, admin, map[string]string{"name": "项目知识库", "description": "新"})
	if w.Code != http.StatusOK {
		t.Fatalf("update: %d %s", w.Code, w.Body.String())
	}

	if w := call(t, h, http.MethodPost, "/v1/auth/register", "", map[string]string{
		"username": "reader", "password": "reader123",
	}); w.Code != http.StatusOK {
		t.Fatalf("register reader: %d %s", w.Code, w.Body.String())
	}
	viewer := loginToken(t, h, "reader", "reader123")
	if w := call(t, h, http.MethodGet, "/v1/knowledge-bases", viewer, nil); w.Code != http.StatusOK {
		t.Errorf("viewer list = %d, want 200", w.Code)
	}
	if w := call(t, h, http.MethodPost, "/v1/knowledge-bases", viewer, map[string]string{"name": "越权库"}); w.Code != http.StatusForbidden {
		t.Errorf("viewer create = %d, want 403", w.Code)
	}
	if w := call(t, h, http.MethodDelete, "/v1/knowledge-bases/default", admin, nil); w.Code != http.StatusUnprocessableEntity {
		t.Errorf("delete default = %d, want 422", w.Code)
	}
	if w := call(t, h, http.MethodDelete, "/v1/knowledge-bases/"+created.KB.ID, admin, nil); w.Code != http.StatusOK {
		t.Errorf("delete custom = %d body=%s", w.Code, w.Body.String())
	}
}

func TestStudentCreatesOnlyPersonalKnowledgeBase(t *testing.T) {
	h := newIdentityGateway(t).Router()
	admin := loginToken(t, h, "admin", "admin123")
	if w := call(t, h, http.MethodPost, "/v1/users", admin, map[string]any{
		"username": "resu", "password": "resu12345", "roles": []string{"student"},
	}); w.Code != http.StatusOK {
		t.Fatalf("create student: %d %s", w.Code, w.Body.String())
	}
	stu := loginToken(t, h, "resu", "resu12345")

	w := call(t, h, http.MethodGet, "/v1/me", stu, nil)
	var me struct {
		UserID string `json:"user_id"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &me); err != nil || me.UserID == "" {
		t.Fatalf("me: %d %s", w.Code, w.Body.String())
	}

	// Arbitrary namespaces still require kb:write, which students do not hold.
	if w := call(t, h, http.MethodPost, "/v1/knowledge-bases", stu, map[string]string{
		"name": "任意命名空间",
	}); w.Code != http.StatusForbidden {
		t.Fatalf("student arbitrary KB = %d, want 403: %s", w.Code, w.Body.String())
	}
	// The caller's own personal library is allowed and makes them kb admin.
	w = call(t, h, http.MethodPost, "/v1/knowledge-bases", stu, map[string]string{
		"name": identity.PersonalKnowledgeBasePrefix + me.UserID,
	})
	if w.Code != http.StatusOK {
		t.Fatalf("student personal KB = %d, want 200: %s", w.Code, w.Body.String())
	}
	var created struct {
		KB struct {
			ID   string `json:"id"`
			Role string `json:"role"`
		} `json:"knowledge_base"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &created); err != nil || created.KB.ID == "" {
		t.Fatalf("personal KB response: %s", w.Body.String())
	}
	if created.KB.Role != identity.KBRoleAdmin {
		t.Errorf("creator role = %q, want %q", created.KB.Role, identity.KBRoleAdmin)
	}
}

func TestMeExposesPermissionsForCookieConsole(t *testing.T) {
	h := newIdentityGateway(t).Router()
	admin := loginToken(t, h, "admin", "admin123")
	w := call(t, h, http.MethodGet, "/v1/me", admin, nil)
	if w.Code != http.StatusOK {
		t.Fatalf("me: %d %s", w.Code, w.Body.String())
	}
	var me struct {
		Permissions []string `json:"permissions"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &me); err != nil {
		t.Fatalf("decode me: %v", err)
	}
	found := false
	for _, perm := range me.Permissions {
		if perm == "*" {
			found = true
		}
	}
	if !found {
		t.Fatalf("admin permissions = %v, want wildcard for embedded console", me.Permissions)
	}
}

func TestCookieAuthRejectsCrossSiteWrites(t *testing.T) {
	h := newIdentityGateway(t).Router()
	token := loginToken(t, h, "admin", "admin123")
	do := func(origin string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodPost, "/v1/auth/logout", nil)
		req.AddCookie(&http.Cookie{Name: AccessCookieName, Value: token})
		if origin != "" {
			req.Header.Set("Origin", origin)
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, req)
		return w
	}
	if w := do("https://evil.example"); w.Code != http.StatusForbidden {
		t.Fatalf("cross-site cookie POST = %d, want 403: %s", w.Code, w.Body.String())
	}
	// httptest.NewRequest uses example.com as Host.
	if w := do("http://example.com"); w.Code != http.StatusOK {
		t.Fatalf("same-origin cookie POST = %d, want 200: %s", w.Code, w.Body.String())
	}
}

func TestKnowledgeBaseRejectsUnknownNamespace(t *testing.T) {
	h := newIdentityGateway(t).Router()
	admin := loginToken(t, h, "admin", "admin123")
	if w := call(t, h, http.MethodPost, "/v1/search", admin, map[string]any{
		"query": "test", "kb_id": "missing", "filters": map[string]string{"kb_id": "default"},
	}); w.Code != http.StatusNotFound {
		t.Errorf("search unknown KB = %d body=%s, want 404", w.Code, w.Body.String())
	}
	if w := call(t, h, http.MethodPost, "/v1/files", admin, map[string]any{
		"file_name": "a.txt", "file_type": "txt", "kb_id": "missing",
	}); w.Code != http.StatusNotFound {
		t.Errorf("upload unknown KB = %d body=%s, want 404", w.Code, w.Body.String())
	}
}

func TestIdentityEditorReadButCannotWrite(t *testing.T) {
	h := newIdentityGateway(t).Router()
	admin := loginToken(t, h, "admin", "admin123")
	call(t, h, http.MethodPost, "/v1/users", admin, map[string]any{
		"username": "bob", "password": "bob12345", "roles": []string{"editor"},
	})

	editor := loginToken(t, h, "bob", "bob12345")
	if w := call(t, h, http.MethodGet, "/v1/users", editor, nil); w.Code != http.StatusOK {
		t.Errorf("editor GET /v1/users = %d, want 200", w.Code)
	}
	if w := call(t, h, http.MethodPost, "/v1/users", editor, map[string]any{
		"username": "x", "password": "xxxxxxxx",
	}); w.Code != http.StatusForbidden {
		t.Errorf("editor POST /v1/users = %d, want 403", w.Code)
	}
}

func TestIdentityAuthErrorMapping(t *testing.T) {
	h := newIdentityGateway(t).Router()

	if w := call(t, h, http.MethodPost, "/v1/auth/login", "", map[string]string{
		"username": "admin", "password": "wrong",
	}); w.Code != http.StatusUnauthorized {
		t.Errorf("wrong password = %d, want 401", w.Code)
	}

	// Self-registration assigns the viewer role.
	w := call(t, h, http.MethodPost, "/v1/auth/register", "", map[string]string{
		"username": "carol", "password": "carol123",
	})
	if w.Code != http.StatusOK {
		t.Fatalf("register: %d %s", w.Code, w.Body.String())
	}
	var reg struct {
		User struct {
			Roles []string `json:"roles"`
		} `json:"user"`
	}
	_ = json.Unmarshal(w.Body.Bytes(), &reg)
	if len(reg.User.Roles) != 1 || reg.User.Roles[0] != "viewer" {
		t.Errorf("registered roles = %v, want [viewer]", reg.User.Roles)
	}

	// Deleting a built-in role is rejected (422 FailedPrecondition).
	admin := loginToken(t, h, "admin", "admin123")
	if w := call(t, h, http.MethodDelete, "/v1/roles/admin", admin, nil); w.Code != http.StatusUnprocessableEntity {
		t.Errorf("delete builtin role = %d, want 422", w.Code)
	}
}
