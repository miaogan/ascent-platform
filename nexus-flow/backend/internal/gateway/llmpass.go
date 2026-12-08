package gateway

import (
	"bufio"
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/capability"
)

// llmProxy forwards OpenAI-compatible requests straight to the llm-gateway.
//
// It exists for callers that need the raw model contract — function calling
// (`tools` / `tool_choice`) in particular — which the RAG agent facade cannot
// express. The llm-gateway already enforces guardrails, quotas and upstream
// failover, so this proxy stays a thin transport.
type llmProxy struct {
	baseURL          string
	serviceToken     string
	embeddingBaseURL string
	embeddingAPIKey  string
	embeddingModel   string
	client           *http.Client
}

func (p *llmProxy) withEmbeddings(rawURL, apiKey, model string) {
	p.embeddingBaseURL = strings.TrimRight(strings.TrimSpace(rawURL), "/")
	p.embeddingAPIKey = strings.TrimSpace(apiKey)
	p.embeddingModel = strings.TrimSpace(model)
}

func newLLMProxy(raw, serviceToken string) *llmProxy {
	raw = strings.TrimRight(strings.TrimSpace(raw), "/")
	if raw == "" {
		return nil
	}
	return &llmProxy{
		baseURL:      raw,
		serviceToken: strings.TrimSpace(serviceToken),
		// Streaming chats can run for a long time; cancellation comes from the
		// caller context, not a fixed client timeout.
		client: &http.Client{Timeout: 0},
	}
}

// llmResult carries the facts the gateway needs to record a capability call.
type llmResult struct {
	Status           int
	ErrorCode        string
	PromptTokens     int
	CompletionTokens int
	TotalTokens      int
	UsageSource      string
	FirstTokenMS     int64
}

// models relays the llm-gateway's read-only model list. Transport failures are
// returned so the caller can emit a structured 502.
func (p *llmProxy) models(w http.ResponseWriter, r *http.Request) error {
	req, err := http.NewRequestWithContext(r.Context(), http.MethodGet, p.baseURL+"/v1/models", nil)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "application/json")
	if p.serviceToken != "" {
		req.Header.Set("Authorization", "Bearer "+p.serviceToken)
	}
	resp, err := p.client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(resp.StatusCode)
	_, err = io.Copy(w, io.LimitReader(resp.Body, 1<<20))
	return err
}

// forward replays raw JSON to the llm-gateway and copies the response back,
// flushing SSE frames as they arrive so tokens are not buffered.
func (p *llmProxy) forward(w http.ResponseWriter, r *http.Request, raw []byte, stream bool) llmResult {
	return p.forwardPath(w, r, "/v1/chat/completions", raw, stream)
}

// embeddings forwards raw OpenAI-compatible embedding requests.
func (p *llmProxy) embeddings(w http.ResponseWriter, r *http.Request, raw []byte) llmResult {
	if p.embeddingBaseURL == "" {
		writeOpenAIErrorCtx(w, http.StatusServiceUnavailable, "embedding provider is not configured", "service_unavailable")
		return llmResult{Status: http.StatusServiceUnavailable, ErrorCode: "service_unavailable", UsageSource: capability.UsageSourceMissing}
	}
	endpoint := p.embeddingBaseURL
	if !strings.HasSuffix(endpoint, "/embeddings") {
		endpoint += "/embeddings"
	}
	var payload map[string]any
	if err := json.Unmarshal(raw, &payload); err != nil {
		writeOpenAIErrorCtx(w, http.StatusBadRequest, "invalid json", "invalid_request_error")
		return llmResult{Status: http.StatusBadRequest, ErrorCode: "invalid_request_error", UsageSource: capability.UsageSourceMissing}
	}
	if p.embeddingModel != "" {
		payload["model"] = p.embeddingModel
	}
	body, _ := json.Marshal(payload)
	req, err := http.NewRequestWithContext(r.Context(), http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		writeOpenAIErrorCtx(w, http.StatusBadGateway, "build embedding request failed", "upstream_error")
		return llmResult{Status: http.StatusBadGateway, ErrorCode: "upstream_error", UsageSource: capability.UsageSourceMissing}
	}
	req.Header.Set("Content-Type", "application/json")
	if p.embeddingAPIKey != "" {
		req.Header.Set("Authorization", "Bearer "+p.embeddingAPIKey)
	}
	resp, err := p.client.Do(req)
	if err != nil {
		writeOpenAIErrorCtx(w, http.StatusServiceUnavailable, "embedding provider unavailable", "service_unavailable")
		return llmResult{Status: http.StatusServiceUnavailable, ErrorCode: "service_unavailable", UsageSource: capability.UsageSourceMissing}
	}
	defer resp.Body.Close()
	responseBody, readErr := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	if readErr != nil {
		writeOpenAIErrorCtx(w, http.StatusBadGateway, "embedding response interrupted", "upstream_error")
		return llmResult{Status: http.StatusBadGateway, ErrorCode: "upstream_error", UsageSource: capability.UsageSourceMissing}
	}
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(resp.StatusCode)
	_, _ = w.Write(responseBody)
	result := llmResult{Status: resp.StatusCode, UsageSource: capability.UsageSourceMissing}
	if resp.StatusCode >= 400 {
		result.ErrorCode = "upstream_error"
	}
	return result
}

func (p *llmProxy) forwardPath(
	w http.ResponseWriter,
	r *http.Request,
	path string,
	raw []byte,
	stream bool,
) llmResult {
	req, err := http.NewRequestWithContext(
		r.Context(), http.MethodPost, p.baseURL+path, bytes.NewReader(raw),
	)
	if err != nil {
		writeOpenAIErrorCtx(w, http.StatusBadGateway, "build upstream request failed", "upstream_error")
		return llmResult{Status: http.StatusBadGateway, ErrorCode: "upstream_error", UsageSource: capability.UsageSourceMissing}
	}
	req.Header.Set("Content-Type", "application/json")
	if p.serviceToken != "" {
		req.Header.Set("Authorization", "Bearer "+p.serviceToken)
	}
	if trace := strings.TrimSpace(r.Header.Get("X-Trace-ID")); trace != "" {
		req.Header.Set("X-Trace-ID", trace)
	}
	started := time.Now()
	resp, err := p.client.Do(req)
	if err != nil {
		writeOpenAIErrorCtx(w, http.StatusBadGateway, "llm gateway unavailable", "upstream_error")
		return llmResult{Status: http.StatusBadGateway, ErrorCode: "upstream_error", UsageSource: capability.UsageSourceMissing}
	}
	defer resp.Body.Close()

	for key, values := range resp.Header {
		switch strings.ToLower(key) {
		case "content-type", "cache-control", "x-accel-buffering":
			for _, value := range values {
				w.Header().Add(key, value)
			}
		}
	}
	if w.Header().Get("Content-Type") == "" && stream {
		w.Header().Set("Content-Type", "text/event-stream")
	}
	w.Header().Set("X-Accel-Buffering", "no")
	w.WriteHeader(resp.StatusCode)

	result := llmResult{Status: resp.StatusCode, UsageSource: capability.UsageSourceMissing}
	if resp.StatusCode >= 400 {
		result.ErrorCode = "upstream_error"
	}
	flusher, _ := w.(http.Flusher)
	if stream && resp.StatusCode >= 200 && resp.StatusCode < 300 {
		result.FirstTokenMS, result.PromptTokens, result.CompletionTokens, result.TotalTokens, result.UsageSource =
			relayLLMStream(w, resp.Body, flusher, started)
		return result
	}

	payload, readErr := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	if readErr != nil && len(payload) == 0 {
		result.ErrorCode = "upstream_error"
		return result
	}
	if _, writeErr := w.Write(payload); writeErr != nil {
		return result
	}
	if resp.StatusCode < 300 {
		if usage, ok := parseLLMUsage(payload); ok {
			result.PromptTokens = usage.PromptTokens
			result.CompletionTokens = usage.CompletionTokens
			result.TotalTokens = usage.TotalTokens
			result.UsageSource = capability.UsageSourceResponse
		}
	} else {
		result.ErrorCode = "upstream_error"
	}
	return result
}

// llmUsage is the token block of an OpenAI-compatible response.
type llmUsage struct {
	PromptTokens     int `json:"prompt_tokens"`
	CompletionTokens int `json:"completion_tokens"`
	TotalTokens      int `json:"total_tokens"`
}

func parseLLMUsage(payload []byte) (llmUsage, bool) {
	var parsed struct {
		Usage *llmUsage `json:"usage"`
	}
	if err := json.Unmarshal(payload, &parsed); err != nil || parsed.Usage == nil {
		return llmUsage{}, false
	}
	usage := *parsed.Usage
	if usage.TotalTokens == 0 {
		usage.TotalTokens = usage.PromptTokens + usage.CompletionTokens
	}
	if usage.TotalTokens == 0 {
		return llmUsage{}, false
	}
	return usage, true
}

// relayLLMStream copies SSE frames through while watching for the first token
// and the trailing usage chunk. first_token measures time from request start to
// the first delta with non-empty content.
func relayLLMStream(w http.ResponseWriter, body io.Reader, flusher http.Flusher, started time.Time) (int64, int, int, int, string) {
	var (
		firstTokenMS int64
		usage        llmUsage
		haveUsage    bool
	)
	reader := bufio.NewReader(body)
	for {
		line, err := reader.ReadString('\n')
		if len(line) > 0 {
			if _, writeErr := io.WriteString(w, line); writeErr != nil {
				break
			}
			if flusher != nil {
				flusher.Flush()
			}
			first, parsed, ok := parseLLMStreamLine(line)
			if first && firstTokenMS == 0 {
				firstTokenMS = time.Since(started).Milliseconds()
			}
			if ok {
				usage, haveUsage = parsed, true
			}
		}
		if err != nil {
			break
		}
	}
	source := capability.UsageSourceMissing
	if haveUsage {
		source = capability.UsageSourceStream
		return firstTokenMS, usage.PromptTokens, usage.CompletionTokens, usage.TotalTokens, source
	}
	return firstTokenMS, 0, 0, 0, source
}

// parseLLMStreamLine reports whether the frame carried content and/or usage.
func parseLLMStreamLine(line string) (bool, llmUsage, bool) {
	trimmed := strings.TrimSpace(line)
	if !strings.HasPrefix(trimmed, "data:") {
		return false, llmUsage{}, false
	}
	data := strings.TrimSpace(strings.TrimPrefix(trimmed, "data:"))
	if data == "" || data == "[DONE]" {
		return false, llmUsage{}, false
	}
	var chunk struct {
		Usage   *llmUsage `json:"usage"`
		Choices []struct {
			Delta struct {
				Content string `json:"content"`
			} `json:"delta"`
		} `json:"choices"`
	}
	if err := json.Unmarshal([]byte(data), &chunk); err != nil {
		return false, llmUsage{}, false
	}
	hasContent := false
	for _, choice := range chunk.Choices {
		if choice.Delta.Content != "" {
			hasContent = true
			break
		}
	}
	if chunk.Usage != nil && chunk.Usage.TotalTokens+chunk.Usage.PromptTokens+chunk.Usage.CompletionTokens > 0 {
		usage := *chunk.Usage
		if usage.TotalTokens == 0 {
			usage.TotalTokens = usage.PromptTokens + usage.CompletionTokens
		}
		return hasContent, usage, true
	}
	return hasContent, llmUsage{}, false
}

// writeOpenAIErrorCtx mirrors writeOpenAIError without a gin context.
func writeOpenAIErrorCtx(w http.ResponseWriter, status int, message, kind string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_, _ = io.WriteString(w, `{"error":{"message":`+quoteJSON(message)+`,"type":"`+kind+`","code":"`+kind+`"}}`)
}

func quoteJSON(value string) string {
	var b strings.Builder
	b.WriteByte('"')
	for _, r := range value {
		switch r {
		case '"':
			b.WriteString(`\"`)
		case '\\':
			b.WriteString(`\\`)
		case '\n':
			b.WriteString(`\n`)
		case '\r':
			b.WriteString(`\r`)
		case '\t':
			b.WriteString(`\t`)
		default:
			b.WriteRune(r)
		}
	}
	b.WriteByte('"')
	return b.String()
}
