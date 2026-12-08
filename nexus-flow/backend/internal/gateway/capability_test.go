package gateway

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/apikey"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
)

// TestLLMPassthroughRecordsCapabilityUsage checks that a raw model call records
// token usage read from the OpenAI-compatible response.
func TestLLMPassthroughRecordsCapabilityUsage(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id":"c1","object":"chat.completion","choices":[{"message":{"role":"assistant","content":"ok"}}],"usage":{"prompt_tokens":5,"completion_tokens":7,"total_tokens":12}}`))
	}))
	defer upstream.Close()

	keyStore := apikey.NewMemoryStore()
	g := newAPIKeyGateway(t, keyStore)
	store := capability.NewMemoryStore(90)
	g.capabilityUsage = store
	g.llm = newLLMProxy(upstream.URL, "")
	plain, _ := createTestKey(t, keyStore, nil, []string{apikey.ScopeChatCompletions})

	body := `{"model":"gpt-test","messages":[{"role":"user","content":"hi"}],"tools":[{"type":"function","function":{"name":"lookup"}}]}`
	req := httptest.NewRequest(http.MethodPost, "/v1/openai/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+plain)
	rec := httptest.NewRecorder()
	g.Router().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d body=%s", rec.Code, rec.Body.String())
	}

	calls, err := store.Calls(context.Background(), capability.Filter{TenantID: "t1", Days: 7})
	if err != nil {
		t.Fatalf("calls: %v", err)
	}
	if len(calls) != 1 {
		t.Fatalf("recorded calls = %d, want 1", len(calls))
	}
	call := calls[0]
	if call.Capability != capability.CapabilityLLM || call.TotalTokens != 12 {
		t.Fatalf("call = %+v", call)
	}
	if call.UsageSource != capability.UsageSourceResponse || call.Status != "success" {
		t.Fatalf("call metadata = %+v", call)
	}
}

// TestModelsProxy checks that /v1/models relays the llm-gateway route aliases.
func TestModelsProxy(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/models" {
			t.Errorf("upstream path = %s", r.URL.Path)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"object":"list","data":[{"id":"gpt-test","object":"model"}]}`))
	}))
	defer upstream.Close()

	store := apikey.NewMemoryStore()
	g := newAPIKeyGateway(t, store)
	g.llm = newLLMProxy(upstream.URL, "")
	plain, _ := createTestKey(t, store, nil, []string{apikey.ScopeChatCompletions})

	req := httptest.NewRequest(http.MethodGet, "/v1/models", nil)
	req.Header.Set("Authorization", "Bearer "+plain)
	rec := httptest.NewRecorder()
	g.Router().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d body=%s", rec.Code, rec.Body.String())
	}
	if !strings.Contains(rec.Body.String(), "gpt-test") {
		t.Fatalf("body = %s", rec.Body.String())
	}
}

// TestCapabilityUsageEndpoints checks the personal usage aggregate, the tenant
// usage extension and the raw call listing.
func TestCapabilityUsageEndpoints(t *testing.T) {
	g := newIdentityGateway(t)
	store := capability.NewMemoryStore(90)
	g.capabilityUsage = store
	h := g.Router()
	admin := loginToken(t, h, "admin", "admin123")

	var me struct {
		UserID string `json:"user_id"`
	}
	if w := call(t, h, http.MethodGet, "/v1/me", admin, nil); w.Code != http.StatusOK {
		t.Fatalf("me: %d %s", w.Code, w.Body.String())
	} else if err := json.Unmarshal(w.Body.Bytes(), &me); err != nil {
		t.Fatalf("decode me: %v", err)
	}

	if err := store.Record(context.Background(), capability.Call{
		TenantID: "default", UserID: me.UserID, Capability: capability.CapabilityLLM,
		Status: "success", HTTPStatus: 200, LatencyMS: 25, TotalTokens: 42,
		UsageSource: capability.UsageSourceResponse, CreatedAt: time.Now().UTC(),
	}); err != nil {
		t.Fatalf("seed record: %v", err)
	}

	var mine struct {
		Usage capability.UsageSummary `json:"usage"`
	}
	w := call(t, h, http.MethodGet, "/v1/usage/me?days=7", admin, nil)
	if w.Code != http.StatusOK {
		t.Fatalf("usage/me: %d %s", w.Code, w.Body.String())
	}
	if err := json.Unmarshal(w.Body.Bytes(), &mine); err != nil {
		t.Fatalf("decode usage/me: %v", err)
	}
	if mine.Usage.Calls != 1 || mine.Usage.TotalTokens != 42 {
		t.Fatalf("usage/me = %+v", mine.Usage)
	}

	var tenantUsage struct {
		Capability capability.UsageSummary `json:"capability"`
	}
	w = call(t, h, http.MethodGet, "/v1/usage", admin, nil)
	if w.Code != http.StatusOK {
		t.Fatalf("usage: %d %s", w.Code, w.Body.String())
	}
	if err := json.Unmarshal(w.Body.Bytes(), &tenantUsage); err != nil {
		t.Fatalf("decode usage: %v", err)
	}
	if tenantUsage.Capability.Calls != 1 {
		t.Fatalf("tenant capability = %+v", tenantUsage.Capability)
	}

	var listing struct {
		Calls []capability.Call `json:"calls"`
	}
	w = call(t, h, http.MethodGet, "/v1/capability-calls?capability=llm", admin, nil)
	if w.Code != http.StatusOK {
		t.Fatalf("capability-calls: %d %s", w.Code, w.Body.String())
	}
	if err := json.Unmarshal(w.Body.Bytes(), &listing); err != nil {
		t.Fatalf("decode calls: %v", err)
	}
	if len(listing.Calls) != 1 || listing.Calls[0].Capability != capability.CapabilityLLM {
		t.Fatalf("calls = %+v", listing.Calls)
	}
}

func TestCapabilityCallsMeIsScopedWithoutTracePermission(t *testing.T) {
	g := newIdentityGateway(t)
	g.capabilityUsage = capability.NewMemoryStore(90)
	h := g.Router()
	admin := loginToken(t, h, "admin", "admin123")

	w := call(t, h, http.MethodPost, "/v1/users", admin, map[string]any{
		"username": "stu", "password": "student123", "roles": []string{"student"},
	})
	if w.Code != http.StatusOK {
		t.Fatalf("create student: %d %s", w.Code, w.Body.String())
	}
	student := loginToken(t, h, "stu", "student123")
	w = call(t, h, http.MethodGet, "/v1/me", student, nil)
	if w.Code != http.StatusOK {
		t.Fatalf("student me: %d %s", w.Code, w.Body.String())
	}
	var me struct {
		UserID string `json:"user_id"`
	}
	_ = json.Unmarshal(w.Body.Bytes(), &me)

	for i, userID := range []string{me.UserID, "someone-else"} {
		if err := g.capabilityUsage.Record(context.Background(), capability.Call{
			TenantID: "default", UserID: userID, Capability: capability.CapabilityLLM,
			Status: "success", HTTPStatus: 200, LatencyMS: int64(10 + i),
			UsageSource: capability.UsageSourceMissing, CreatedAt: time.Now().UTC(),
		}); err != nil {
			t.Fatalf("seed record %d: %v", i, err)
		}
	}

	w = call(t, h, http.MethodGet, "/v1/capability-calls/me?days=7", student, nil)
	if w.Code != http.StatusOK {
		t.Fatalf("personal calls: %d %s", w.Code, w.Body.String())
	}
	var listing struct {
		Calls []capability.Call `json:"calls"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &listing); err != nil {
		t.Fatalf("decode calls: %v", err)
	}
	if len(listing.Calls) != 1 || listing.Calls[0].UserID != me.UserID {
		t.Fatalf("personal calls = %+v", listing.Calls)
	}
}
