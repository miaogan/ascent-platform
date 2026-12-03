package gateway

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/apikey"
)

// TestOpenAIToolsPassthrough checks that a request carrying tools bypasses the
// RAG agent and is replayed verbatim to the llm-gateway, with the upstream
// response returned unchanged.
func TestOpenAIToolsPassthrough(t *testing.T) {
	gin.SetMode(gin.TestMode)
	var (
		receivedPath  string
		receivedBody  map[string]any
		receivedAuth  string
		receivedTrace string
	)
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		receivedPath = r.URL.Path
		receivedAuth = r.Header.Get("Authorization")
		receivedTrace = r.Header.Get("X-Trace-ID")
		_ = json.NewDecoder(r.Body).Decode(&receivedBody)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id":"chatcmpl-1","object":"chat.completion","choices":[{"index":0,"message":{"role":"assistant","content":null,"tool_calls":[{"id":"call_1","type":"function","function":{"name":"lookup","arguments":"{\"q\":\"hi\"}"}}]},"finish_reason":"tool_calls"}]}`))
	}))
	defer upstream.Close()

	store := apikey.NewMemoryStore()
	g := newAPIKeyGateway(t, store)
	// Point the RAG agent at an unreachable address: the tools path must not use it.
	g.rag = newRAGProxy("http://127.0.0.1:1")
	g.llm = newLLMProxy(upstream.URL, "svc-token")
	plain, _ := createTestKey(t, store, nil, []string{apikey.ScopeChatCompletions})

	body := `{"model":"gpt-test","messages":[{"role":"user","content":"hi"}],"tools":[{"type":"function","function":{"name":"lookup","parameters":{"type":"object"}}}],"tool_choice":"auto"}`
	req := httptest.NewRequest(http.MethodPost, "/v1/openai/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+plain)
	req.Header.Set("X-Trace-ID", "trace-9")
	rec := httptest.NewRecorder()
	g.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d body=%s", rec.Code, rec.Body.String())
	}
	if receivedPath != "/v1/chat/completions" {
		t.Fatalf("upstream path = %s", receivedPath)
	}
	if receivedAuth != "Bearer svc-token" {
		t.Fatalf("upstream auth = %q", receivedAuth)
	}
	if receivedTrace != "trace-9" {
		t.Fatalf("upstream trace = %q", receivedTrace)
	}
	if _, ok := receivedBody["tools"]; !ok {
		t.Fatalf("upstream body lost tools: %+v", receivedBody)
	}
	if receivedBody["tool_choice"] != "auto" {
		t.Fatalf("upstream tool_choice = %v", receivedBody["tool_choice"])
	}
	out := rec.Body.String()
	if !strings.Contains(out, `"tool_calls"`) || !strings.Contains(out, `"chatcmpl-1"`) {
		t.Fatalf("response not passed through: %s", out)
	}
}

// TestOpenAIToolsStreamPassthrough checks SSE frames are relayed unchanged.
func TestOpenAIToolsStreamPassthrough(t *testing.T) {
	gin.SetMode(gin.TestMode)
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		flusher, _ := w.(http.Flusher)
		for _, frame := range []string{
			`{"id":"c1","object":"chat.completion.chunk","delta":{"tool_calls":[{"index":0,"id":"call_1"}]}}`,
			`{"id":"c1","object":"chat.completion.chunk","delta":{"content":""},"finish_reason":"tool_calls"}`,
		} {
			_, _ = io.WriteString(w, "data: "+frame+"\n\n")
			if flusher != nil {
				flusher.Flush()
			}
		}
		_, _ = io.WriteString(w, "data: [DONE]\n\n")
	}))
	defer upstream.Close()

	store := apikey.NewMemoryStore()
	g := newAPIKeyGateway(t, store)
	g.llm = newLLMProxy(upstream.URL, "")
	plain, _ := createTestKey(t, store, nil, []string{apikey.ScopeChatCompletions})

	body := `{"model":"gpt-test","stream":true,"messages":[{"role":"user","content":"hi"}],"tools":[{"type":"function","function":{"name":"lookup"}}]}`
	req := httptest.NewRequest(http.MethodPost, "/v1/openai/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+plain)
	rec := httptest.NewRecorder()
	g.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d body=%s", rec.Code, rec.Body.String())
	}
	out := rec.Body.String()
	if !strings.Contains(out, `"tool_calls"`) || !strings.Contains(out, "data: [DONE]") {
		t.Fatalf("stream not relayed: %s", out)
	}
	if got := rec.Header().Get("Content-Type"); !strings.HasPrefix(got, "text/event-stream") {
		t.Fatalf("content-type = %q", got)
	}
}

// TestOpenAIRouteHeaderForcesPassthrough checks that a request without tools can
// still opt into the raw model path (persisted tool dialogue, JSON mode, etc.).
func TestOpenAIRouteHeaderForcesPassthrough(t *testing.T) {
	gin.SetMode(gin.TestMode)
	var received map[string]any
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewDecoder(r.Body).Decode(&received)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id":"chatcmpl-raw","object":"chat.completion","choices":[{"message":{"role":"assistant","content":"ok"}}]}`))
	}))
	defer upstream.Close()

	store := apikey.NewMemoryStore()
	g := newAPIKeyGateway(t, store)
	g.rag = newRAGProxy("http://127.0.0.1:1")
	g.llm = newLLMProxy(upstream.URL, "")
	plain, _ := createTestKey(t, store, nil, []string{apikey.ScopeChatCompletions})

	body := `{"model":"deepseek-chat","messages":[{"role":"system","content":"sys"},{"role":"user","content":"hi"}]}`
	req := httptest.NewRequest(http.MethodPost, "/v1/openai/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+plain)
	req.Header.Set("X-NexusFlow-Route", "llm")
	rec := httptest.NewRecorder()
	g.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d body=%s", rec.Code, rec.Body.String())
	}
	messages, _ := received["messages"].([]any)
	if len(messages) != 2 {
		t.Fatalf("raw path lost messages: %+v", received)
	}
	if !strings.Contains(rec.Body.String(), `"chatcmpl-raw"`) {
		t.Fatalf("response not passed through: %s", rec.Body.String())
	}
}

// TestOpenAIToolsUnconfigured ensures a clear error when no llm-gateway is set.
func TestOpenAIToolsUnconfigured(t *testing.T) {
	gin.SetMode(gin.TestMode)
	store := apikey.NewMemoryStore()
	g := newAPIKeyGateway(t, store)
	g.rag = newRAGProxy("http://127.0.0.1:1")
	plain, _ := createTestKey(t, store, nil, []string{apikey.ScopeChatCompletions})

	body := `{"messages":[{"role":"user","content":"hi"}],"tools":[{"type":"function","function":{"name":"lookup"}}]}`
	req := httptest.NewRequest(http.MethodPost, "/v1/openai/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+plain)
	rec := httptest.NewRecorder()
	g.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("status = %d body=%s", rec.Code, rec.Body.String())
	}
	if !strings.Contains(rec.Body.String(), "tool calling is not configured") {
		t.Fatalf("body = %s", rec.Body.String())
	}
}
