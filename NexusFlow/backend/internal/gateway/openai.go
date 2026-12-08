package gateway

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
	"github.com/nexusflow/nexusflow/backend/internal/identity"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

const (
	// maxOpenAIMaxTokens matches the hub's ChatRequest upper bound.
	maxOpenAIMaxTokens = 32768
	// maxOpenAISystemChars matches the hub's system_prompt length limit.
	maxOpenAISystemChars = 8000
)

// openAIMessage accepts either a plain string or a content-part array, which
// covers the text-only subset used by OpenAI-compatible clients. Tool messages
// additionally carry tool_call_id / tool_calls; they are preserved verbatim by
// the raw passthrough path.
type openAIMessage struct {
	Role       string          `json:"role"`
	Content    json.RawMessage `json:"content"`
	ToolCalls  json.RawMessage `json:"tool_calls"`
	ToolCallID string          `json:"tool_call_id"`
}

type openAIChatRequest struct {
	Model               string              `json:"model"`
	Messages            []openAIMessage     `json:"messages"`
	Stream              bool                `json:"stream"`
	StreamOptions       *openAIStreamOption `json:"stream_options"`
	Metadata            map[string]string   `json:"metadata"`
	KBID                string              `json:"kb_id"`
	ConversationID      string              `json:"conversation_id"`
	TopK                int                 `json:"top_k"`
	Temperature         *float64            `json:"temperature"`
	MaxTokens           *int                `json:"max_tokens"`
	MaxCompletionTokens *int                `json:"max_completion_tokens"`
	Tools               json.RawMessage     `json:"tools"`
	ToolChoice          json.RawMessage     `json:"tool_choice"`
}

// usesTools reports whether the caller relies on the raw OpenAI function-calling
// contract. Those requests bypass the RAG agent (which only handles plain chat)
// and are forwarded verbatim to the llm-gateway.
func (r openAIChatRequest) usesTools() bool {
	if len(r.Tools) > 0 && string(r.Tools) != "null" {
		return true
	}
	for _, message := range r.Messages {
		if message.Role == "tool" || message.ToolCallID != "" {
			return true
		}
		if len(message.ToolCalls) > 0 && string(message.ToolCalls) != "null" {
			return true
		}
	}
	return false
}

type openAIStreamOption struct {
	IncludeUsage bool `json:"include_usage"`
}

// openAIUsage carries real token counts reported by the RAG agent.
type openAIUsage struct {
	PromptTokens     int `json:"prompt_tokens"`
	CompletionTokens int `json:"completion_tokens"`
	TotalTokens      int `json:"total_tokens"`
}

type openAIHistoryMessage struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// ragChatRequest mirrors the Agent Hub /v1/chat payload. Stateless requests
// carry the caller-supplied history so external clients stay self-contained.
type ragChatRequest struct {
	Message        string                 `json:"message"`
	ConversationID string                 `json:"conversation_id,omitempty"`
	KBID           string                 `json:"kb_id,omitempty"`
	TopK           int                    `json:"top_k,omitempty"`
	History        []openAIHistoryMessage `json:"history,omitempty"`
	Stateless      bool                   `json:"stateless,omitempty"`
	SystemPrompt   string                 `json:"system_prompt,omitempty"`
	Temperature    *float64               `json:"temperature,omitempty"`
	MaxTokens      int                    `json:"max_tokens,omitempty"`
}

type openAIUpstreamResponse struct {
	ConversationID string           `json:"conversation_id"`
	MessageID      string           `json:"message_id"`
	Answer         string           `json:"answer"`
	Citations      []map[string]any `json:"citations"`
	TraceID        string           `json:"trace_id"`
	CreatedAt      string           `json:"created_at"`
	Usage          *openAIUsage     `json:"usage"`
}

// openAIChat is the OpenAI-compatible facade over the RAG agent. It accepts
// either an API key or a console JWT and relays citations on the response.
func (g *Gateway) openAIChat(c *gin.Context) {
	if principal, ok := g.effectivePrincipal(c); ok {
		c.Request = c.Request.WithContext(tenant.With(c.Request.Context(), principal))
	} else {
		return
	}
	req, raw, ok := g.readOpenAIBody(c)
	if !ok {
		return
	}
	started := time.Now()
	// Function-calling requests are forwarded verbatim: the RAG agent facade only
	// speaks plain chat, while the llm-gateway preserves the full OpenAI contract.
	// `X-NexusFlow-Route: llm` forces the same path for clients that need the raw
	// model contract even when the current turn carries no tools (e.g. the final
	// answer round after tool results).
	if req.usesTools() || strings.EqualFold(strings.TrimSpace(c.GetHeader("X-NexusFlow-Route")), "llm") {
		if g.llm == nil {
			writeOpenAIError(c, http.StatusServiceUnavailable, "tool calling is not configured", "service_unavailable")
			return
		}
		if !g.allowQuery(c) {
			return
		}
		g.recordQuery(c)
		result := g.llm.forward(c.Writer, c.Request, raw, req.Stream)
		status := "success"
		if result.Status >= 400 || result.ErrorCode != "" {
			status = "error"
		}
		g.recordCapability(c, capability.Call{
			Capability:       capability.CapabilityLLM,
			Model:            req.Model,
			Route:            "llm",
			Status:           status,
			HTTPStatus:       result.Status,
			ErrorCode:        result.ErrorCode,
			LatencyMS:        time.Since(started).Milliseconds(),
			FirstTokenMS:     result.FirstTokenMS,
			PromptTokens:     result.PromptTokens,
			CompletionTokens: result.CompletionTokens,
			TotalTokens:      result.TotalTokens,
			UsageSource:      result.UsageSource,
		})
		return
	}
	if !g.requireRAG(c) {
		return
	}
	message, history, systemPrompt, ok := openAIHistory(req.Messages)
	if !ok {
		writeOpenAIError(c, http.StatusBadRequest, "messages must contain a non-empty user message", "invalid_request_error")
		return
	}
	if req.Temperature != nil && (*req.Temperature < 0 || *req.Temperature > 2) {
		writeOpenAIError(c, http.StatusBadRequest, "temperature must be between 0 and 2", "invalid_request_error")
		return
	}
	maxTokens := 0
	hasMaxTokens := false
	if req.MaxTokens != nil {
		maxTokens, hasMaxTokens = *req.MaxTokens, true
	} else if req.MaxCompletionTokens != nil {
		maxTokens, hasMaxTokens = *req.MaxCompletionTokens, true
	}
	if hasMaxTokens && (maxTokens < 1 || maxTokens > maxOpenAIMaxTokens) {
		writeOpenAIError(c, http.StatusBadRequest, fmt.Sprintf("max_tokens must be between 1 and %d", maxOpenAIMaxTokens), "invalid_request_error")
		return
	}
	if !g.allowQuery(c) {
		return
	}

	kbID := strings.TrimSpace(req.KBID)
	if kbID == "" {
		kbID = strings.TrimSpace(req.Metadata["kb_id"])
	}
	if kbID == "" {
		kbID = strings.TrimSpace(c.GetHeader("X-KB-ID"))
	}
	resolvedKB, role, ok := g.resolveKnowledgeBase(c, kbID)
	if !ok {
		return
	}
	if !requireKBRole(c, role, identity.KBRoleViewer) {
		return
	}
	if workflowID := strings.TrimSpace(req.Metadata["workflow_id"]); workflowID != "" {
		text, err := g.chatWorkflowContext(c, workflowID, resolvedKB, message)
		if err != nil {
			writeWorkflowSelectionError(c, err)
			return
		}
		if text != "" {
			systemPrompt = mergeSystemPrompt(systemPrompt, text)
		}
	}

	payload := ragChatRequest{
		Message:      message,
		KBID:         g.kbIndexID(c, resolvedKB),
		TopK:         req.TopK,
		SystemPrompt: systemPrompt,
		Temperature:  req.Temperature,
		MaxTokens:    maxTokens,
	}
	if req.ConversationID != "" {
		// A caller-managed conversation reuses the hub store.
		payload.ConversationID = req.ConversationID
	} else {
		payload.Stateless = true
		payload.History = history
	}
	body, err := json.Marshal(payload)
	if err != nil {
		writeOpenAIError(c, http.StatusBadRequest, "encode request: "+err.Error(), "invalid_request_error")
		return
	}

	if req.Stream {
		g.openAIStream(c, req, body, started)
		return
	}
	g.openAIComplete(c, req, promptTokens(message, history, systemPrompt), body, started)
}

func (g *Gateway) readOpenAIBody(c *gin.Context) (openAIChatRequest, []byte, bool) {
	c.Request.Body = http.MaxBytesReader(c.Writer, c.Request.Body, maxChatBodyBytes)
	raw, err := io.ReadAll(c.Request.Body)
	if err != nil {
		writeOpenAIError(c, http.StatusBadRequest, "read body: "+err.Error(), "invalid_request_error")
		return openAIChatRequest{}, nil, false
	}
	var req openAIChatRequest
	if err := json.Unmarshal(raw, &req); err != nil {
		writeOpenAIError(c, http.StatusBadRequest, "invalid json: "+err.Error(), "invalid_request_error")
		return openAIChatRequest{}, nil, false
	}
	return req, raw, true
}

// openAIHistory picks the last user message, flattens prior user/assistant
// turns into the hub's history field, and joins system prompts into
// system_prompt so callers can steer the RAG assistant.
func openAIHistory(messages []openAIMessage) (string, []openAIHistoryMessage, string, bool) {
	last := -1
	for i := len(messages) - 1; i >= 0; i-- {
		if messages[i].Role == "user" && openAIContentText(messages[i].Content) != "" {
			last = i
			break
		}
	}
	if last < 0 {
		return "", nil, "", false
	}

	history := make([]openAIHistoryMessage, 0, last)
	var systems []string
	for _, m := range messages[:last] {
		text := openAIContentText(m.Content)
		if text == "" {
			continue
		}
		switch m.Role {
		case "system", "developer":
			systems = append(systems, text)
		case "user", "assistant":
			history = append(history, openAIHistoryMessage{Role: m.Role, Content: text})
		}
	}
	const maxHistory = 50
	if len(history) > maxHistory {
		history = history[len(history)-maxHistory:]
	}
	return openAIContentText(messages[last].Content), history, joinSystemPrompt(systems), true
}

// joinSystemPrompt concatenates system messages, capped to the hub's limit.
func joinSystemPrompt(systems []string) string {
	if len(systems) == 0 {
		return ""
	}
	joined := strings.TrimSpace(strings.Join(systems, "\n\n"))
	runes := []rune(joined)
	if len(runes) > maxOpenAISystemChars {
		joined = string(runes[:maxOpenAISystemChars])
	}
	return joined
}

// promptTokens estimates prompt usage including any caller-supplied system
// prompt, which the hub prepends to the model input.
func promptTokens(message string, history []openAIHistoryMessage, systemPrompt string) int {
	total := approxTokens(message) + approxTokens(systemPrompt)
	for _, h := range history {
		total += approxTokens(h.Content)
	}
	return total
}

// openAIContentText extracts text from a string or content-part array.
func openAIContentText(raw json.RawMessage) string {
	if len(raw) == 0 {
		return ""
	}
	var text string
	if err := json.Unmarshal(raw, &text); err == nil {
		return strings.TrimSpace(text)
	}
	var parts []struct {
		Type string `json:"type"`
		Text string `json:"text"`
	}
	if err := json.Unmarshal(raw, &parts); err == nil {
		var b strings.Builder
		for _, p := range parts {
			if p.Type == "" || p.Type == "text" {
				b.WriteString(p.Text)
			}
		}
		return strings.TrimSpace(b.String())
	}
	return ""
}

func (g *Gateway) openAIComplete(
	c *gin.Context,
	req openAIChatRequest,
	promptTokenCount int,
	body []byte,
	started time.Time,
) {
	resp, err := g.rag.do(c, http.MethodPost, "/v1/chat", body)
	if err != nil {
		g.logger.Error("rag agent request failed", "path", "/v1/chat", "error", err)
		writeOpenAIError(c, http.StatusBadGateway, "rag agent unavailable", "upstream_error")
		g.recordChatCapability(c, started, openAIModel(req), "error", http.StatusBadGateway, "upstream_error", 0, nil, capability.UsageSourceMissing)
		return
	}
	defer resp.Body.Close()

	payload, _ := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if resp.StatusCode != http.StatusOK {
		writeOpenAIError(c, http.StatusBadGateway, upstreamErrorMessage(payload), "upstream_error")
		g.recordChatCapability(c, started, openAIModel(req), "error", http.StatusBadGateway, "upstream_error", 0, nil, capability.UsageSourceMissing)
		return
	}
	var out openAIUpstreamResponse
	if err := json.Unmarshal(payload, &out); err != nil {
		writeOpenAIError(c, http.StatusBadGateway, "invalid upstream response", "upstream_error")
		return
	}
	g.recordQuery(c)

	// Prefer real token usage from the RAG agent; fall back to a character
	// estimate for hubs that do not report usage.
	usage := openAIUsage{
		PromptTokens:     promptTokenCount,
		CompletionTokens: approxTokens(out.Answer),
	}
	usage.TotalTokens = usage.PromptTokens + usage.CompletionTokens
	// Only real upstream usage is persisted; the estimate above still backs the
	// OpenAI-compatible response for hubs that do not report usage.
	var recorded *openAIUsage
	if out.Usage != nil && (out.Usage.PromptTokens > 0 || out.Usage.CompletionTokens > 0) {
		real := *out.Usage
		if real.TotalTokens == 0 {
			real.TotalTokens = real.PromptTokens + real.CompletionTokens
		}
		usage = real
		recorded = &real
	}
	source := capability.UsageSourceMissing
	if recorded != nil {
		source = capability.UsageSourceResponse
	}
	g.recordChatCapability(c, started, openAIModel(req), "success", http.StatusOK, "", 0, recorded, source)

	c.JSON(http.StatusOK, gin.H{
		"id":      "chatcmpl-" + uuid.NewString(),
		"object":  "chat.completion",
		"created": time.Now().Unix(),
		"model":   openAIModel(req),
		"choices": []gin.H{{
			"index": 0,
			"message": gin.H{
				"role":      "assistant",
				"content":   out.Answer,
				"citations": nonNilCitations(out.Citations),
			},
			"finish_reason": "stop",
		}},
		"usage":           usage,
		"citations":       nonNilCitations(out.Citations),
		"conversation_id": out.ConversationID,
		"trace_id":        out.TraceID,
	})
}

func (g *Gateway) openAIStream(
	c *gin.Context,
	req openAIChatRequest,
	body []byte,
	started time.Time,
) {
	resp, err := g.rag.do(c, http.MethodPost, "/v1/chat/stream", body)
	if err != nil {
		g.logger.Error("rag agent stream failed", "error", err)
		writeOpenAIError(c, http.StatusBadGateway, "rag agent unavailable", "upstream_error")
		g.recordChatCapability(c, started, openAIModel(req), "error", http.StatusBadGateway, "upstream_error", 0, nil, capability.UsageSourceMissing)
		return
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		payload, _ := io.ReadAll(io.LimitReader(resp.Body, maxChatBodyBytes))
		writeOpenAIError(c, http.StatusBadGateway, upstreamErrorMessage(payload), "upstream_error")
		g.recordChatCapability(c, started, openAIModel(req), "error", http.StatusBadGateway, "upstream_error", 0, nil, capability.UsageSourceMissing)
		return
	}

	c.Header("Content-Type", "text/event-stream")
	c.Header("Cache-Control", "no-cache")
	c.Header("Connection", "keep-alive")
	c.Header("X-Accel-Buffering", "no")
	c.Status(http.StatusOK)
	g.recordQuery(c)

	flusher, _ := c.Writer.(http.Flusher)
	id := "chatcmpl-" + uuid.NewString()
	created := time.Now().Unix()
	model := openAIModel(req)
	citations := []map[string]any{}
	var usage *openAIUsage
	sentContent := false
	var firstTokenMS int64

	writeChunk := func(delta gin.H, finish string) bool {
		chunk := gin.H{
			"id":      id,
			"object":  "chat.completion.chunk",
			"created": created,
			"model":   model,
			"choices": []gin.H{{
				"index":         0,
				"delta":         delta,
				"finish_reason": nil,
			}},
		}
		if finish != "" {
			chunk["choices"] = []gin.H{{
				"index":         0,
				"delta":         delta,
				"finish_reason": finish,
			}}
			if len(citations) > 0 {
				chunk["citations"] = citations
			}
		}
		data, err := json.Marshal(chunk)
		if err != nil {
			return false
		}
		if _, err := fmt.Fprintf(c.Writer, "data: %s\n\n", data); err != nil {
			return false
		}
		if flusher != nil {
			flusher.Flush()
		}
		return true
	}

	if !writeChunk(gin.H{"role": "assistant"}, "") {
		return
	}

	scanner := bufio.NewScanner(resp.Body)
	scanner.Buffer(make([]byte, 0, 64*1024), 4<<20)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if !strings.HasPrefix(line, "data:") {
			continue
		}
		data := strings.TrimSpace(strings.TrimPrefix(line, "data:"))
		if data == "" || data == "[DONE]" {
			continue
		}
		var event struct {
			Type      string           `json:"type"`
			Content   string           `json:"content"`
			Error     string           `json:"error"`
			Answer    string           `json:"answer"`
			Citations []map[string]any `json:"citations"`
			Usage     *openAIUsage     `json:"usage"`
		}
		if err := json.Unmarshal([]byte(data), &event); err != nil {
			continue
		}
		switch event.Type {
		case "token":
			if event.Content == "" {
				continue
			}
			if firstTokenMS == 0 {
				firstTokenMS = time.Since(started).Milliseconds()
			}
			sentContent = true
			if !writeChunk(gin.H{"content": event.Content}, "") {
				return
			}
		case "sources", "done":
			if len(event.Citations) > 0 {
				citations = event.Citations
			}
			if event.Usage != nil {
				event.Usage.TotalTokens = event.Usage.PromptTokens + event.Usage.CompletionTokens
				usage = event.Usage
			}
			// Some intent/skill paths only emit the final answer in done.
			if event.Type == "done" && !sentContent && event.Answer != "" {
				sentContent = true
				if !writeChunk(gin.H{"content": event.Answer}, "") {
					return
				}
			}
		case "error":
			failure, _ := json.Marshal(gin.H{
				"error": gin.H{"message": event.Error, "type": "upstream_error"},
			})
			_, _ = fmt.Fprintf(c.Writer, "data: %s\n\n", failure)
			if flusher != nil {
				flusher.Flush()
			}
			_, _ = io.WriteString(c.Writer, "data: [DONE]\n\n")
			g.recordChatCapability(c, started, model, "error", http.StatusOK, "upstream_error", firstTokenMS, usage, capability.UsageSourceStream)
			return
		}
	}

	if !writeChunk(gin.H{}, "stop") {
		return
	}
	if req.StreamOptions != nil && req.StreamOptions.IncludeUsage && usage != nil {
		// OpenAI streams usage in a final chunk with an empty choices array
		// when the caller asks for include_usage.
		chunk := gin.H{
			"id":      id,
			"object":  "chat.completion.chunk",
			"created": created,
			"model":   model,
			"choices": []gin.H{},
			"usage":   usage,
		}
		if data, err := json.Marshal(chunk); err == nil {
			if _, err := fmt.Fprintf(c.Writer, "data: %s\n\n", data); err != nil {
				return
			}
		}
	}
	if flusher != nil {
		flusher.Flush()
	}
	source := capability.UsageSourceMissing
	if usage != nil {
		source = capability.UsageSourceStream
	}
	g.recordChatCapability(c, started, model, "success", http.StatusOK, "", firstTokenMS, usage, source)
	_, _ = io.WriteString(c.Writer, "data: [DONE]\n\n")
}

// recordChatCapability stores a RAG-backed chat turn (OpenAI facade).
func (g *Gateway) recordChatCapability(
	c *gin.Context,
	started time.Time,
	model, status string,
	httpStatus int,
	errorCode string,
	firstTokenMS int64,
	usage *openAIUsage,
	source string,
) {
	call := capability.Call{
		Capability:   capability.CapabilityChat,
		Model:        model,
		Route:        "rag",
		Status:       status,
		HTTPStatus:   httpStatus,
		ErrorCode:    errorCode,
		LatencyMS:    time.Since(started).Milliseconds(),
		FirstTokenMS: firstTokenMS,
		UsageSource:  source,
	}
	if usage != nil {
		call.PromptTokens = usage.PromptTokens
		call.CompletionTokens = usage.CompletionTokens
		call.TotalTokens = usage.TotalTokens
	}
	g.recordCapability(c, call)
}

func openAIModel(req openAIChatRequest) string {
	if strings.TrimSpace(req.Model) != "" {
		return req.Model
	}
	return "nexusflow"
}

func writeOpenAIError(c *gin.Context, status int, message, kind string) {
	c.JSON(status, gin.H{
		"error": gin.H{
			"message": message,
			"type":    kind,
			"code":    kind,
		},
	})
}

// upstreamErrorMessage extracts the {"error": "..."} shape used by the hub.
func upstreamErrorMessage(payload []byte) string {
	var body struct {
		Error json.RawMessage `json:"error"`
	}
	if err := json.Unmarshal(payload, &body); err == nil && len(body.Error) > 0 {
		var text string
		if json.Unmarshal(body.Error, &text) == nil && text != "" {
			return text
		}
		var obj struct {
			Message string `json:"message"`
		}
		if json.Unmarshal(body.Error, &obj) == nil && obj.Message != "" {
			return obj.Message
		}
	}
	return "upstream request failed"
}

func nonNilCitations(in []map[string]any) []map[string]any {
	if in == nil {
		return []map[string]any{}
	}
	return in
}

// approxTokens estimates token usage at ~4 characters per token.
func approxTokens(text string) int {
	runes := []rune(strings.TrimSpace(text))
	if len(runes) == 0 {
		return 0
	}
	return (len(runes) + 3) / 4
}
