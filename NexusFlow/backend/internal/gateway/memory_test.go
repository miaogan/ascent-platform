package gateway

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"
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
	if want := "limit=10&tenant_id=code_learning&user_id=user-1"; upstreamQuery != want {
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
