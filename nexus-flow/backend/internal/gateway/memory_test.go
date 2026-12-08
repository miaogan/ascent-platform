package gateway

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/apikey"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

func memoryTestContext(method, path string, body []byte) (*gin.Context, *httptest.ResponseRecorder) {
	gin.SetMode(gin.TestMode)
	recorder := httptest.NewRecorder()
	ctx, _ := gin.CreateTestContext(recorder)
	req := httptest.NewRequest(method, path, bytes.NewReader(body))
	ctx.Request = req.WithContext(tenant.With(req.Context(), tenant.Principal{
		TenantID: "code_learning",
		UserID:   "user-1",
	}))
	return ctx, recorder
}

func TestListMemoriesInjectsAuthenticatedOwner(t *testing.T) {
	var upstreamPath string
	var upstreamQuery string
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		upstreamPath = r.URL.Path
		upstreamQuery = r.URL.Query().Encode()
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`[{"id":"m1","content":"weekend only"}]`))
	}))
	defer upstream.Close()

	g := &Gateway{rag: newRAGProxy(upstream.URL)}
	ctx, recorder := memoryTestContext(http.MethodGet, "/v1/memories?limit=10", nil)
	g.listMemories(ctx)

	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s", recorder.Code, recorder.Body.String())
	}
	if upstreamPath != "/v1/memories" {
		t.Fatalf("path = %q", upstreamPath)
	}
	if want := "account_id=user-1&limit=10&persona_id=_default&profile=private&shareable=false&team_id=_default&tenant_id=code_learning&user_id=user-1"; upstreamQuery != want {
		t.Fatalf("query = %q, want %q", upstreamQuery, want)
	}
}

func TestExtractMemoriesOverridesCallerOwner(t *testing.T) {
	var body map[string]any
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Fatalf("decode body: %v", err)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"created":1,"merged":0,"memories":[{"id":"m2","content":"杭州"}]}`))
	}))
	defer upstream.Close()

	g := &Gateway{rag: newRAGProxy(upstream.URL)}
	payload, _ := json.Marshal(map[string]any{
		"tenant_id": "attacker",
		"user_id":   "someone-else",
		"messages": []map[string]string{
			{"role": "user", "content": "更想留在杭州"},
		},
	})
	ctx, recorder := memoryTestContext(http.MethodPost, "/v1/memories/extract", payload)
	g.extractMemories(ctx)

	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s", recorder.Code, recorder.Body.String())
	}
	if body["tenant_id"] != "code_learning" || body["user_id"] != "user-1" {
		t.Fatalf("owner was not overwritten: %+v", body)
	}
}

func TestDeleteMemoryInjectsAuthenticatedOwner(t *testing.T) {
	var upstreamPath string
	var upstreamQuery string
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		upstreamPath = r.URL.Path
		upstreamQuery = r.URL.Query().Encode()
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"deleted":true}`))
	}))
	defer upstream.Close()

	g := &Gateway{rag: newRAGProxy(upstream.URL)}
	ctx, recorder := memoryTestContext(http.MethodDelete, "/v1/memories/m1", nil)
	ctx.Params = gin.Params{{Key: "id", Value: "m1"}}
	g.deleteMemory(ctx)

	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s", recorder.Code, recorder.Body.String())
	}
	if upstreamPath != "/v1/memories/m1" {
		t.Fatalf("path = %q", upstreamPath)
	}
	if want := "tenant_id=code_learning&user_id=user-1"; upstreamQuery != want {
		t.Fatalf("query = %q, want %q", upstreamQuery, want)
	}
}

func TestMemoryAPIKeyDelegatesEndUserWithoutDroppingScope(t *testing.T) {
	var body map[string]any
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Fatalf("decode body: %v", err)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"memories":[],"source":"empty"}`))
	}))
	defer upstream.Close()

	gin.SetMode(gin.TestMode)
	recorder := httptest.NewRecorder()
	ctx, _ := gin.CreateTestContext(recorder)
	req := httptest.NewRequest(http.MethodPost, "/v1/memories/search", bytes.NewReader([]byte(
		`{"query":"hello","scope":{"account_id":"user-1","persona_id":"persona-a","team_id":"team-a","profile":"private","shareable":false}}`,
	)))
	req.Header.Set("X-User-ID", "user-1")
	principal := tenant.Principal{
		TenantID: "code_learning",
		UserID:   "apikey:k1",
		Roles:    []string{"api"},
	}
	req = req.WithContext(apikey.With(tenant.With(req.Context(), principal), apikey.Key{
		ID:       "k1",
		TenantID: "code_learning",
	}))
	ctx.Request = req

	g := &Gateway{rag: newRAGProxy(upstream.URL)}
	g.searchMemories(ctx)

	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s", recorder.Code, recorder.Body.String())
	}
	if body["user_id"] != "user-1" || body["tenant_id"] != "code_learning" {
		t.Fatalf("delegated owner not propagated: %+v", body)
	}
	scope, _ := body["scope"].(map[string]any)
	if scope["account_id"] != "user-1" || scope["persona_id"] != "persona-a" {
		t.Fatalf("scope = %+v", scope)
	}
}

func TestMemoryJWTMayNotSwitchAccountThroughScope(t *testing.T) {
	payload, _ := json.Marshal(map[string]any{
		"query": "hello",
		"scope": map[string]any{
			"account_id": "someone-else",
			"persona_id": "persona-a",
			"team_id":    "team-a",
			"profile":    "private",
			"shareable":  false,
		},
	})
	ctx, recorder := memoryTestContext(http.MethodPost, "/v1/memories/search", payload)
	g := &Gateway{rag: newRAGProxy("http://127.0.0.1:1")}
	g.searchMemories(ctx)
	if recorder.Code != http.StatusForbidden {
		t.Fatalf("status = %d, want 403", recorder.Code)
	}
}
