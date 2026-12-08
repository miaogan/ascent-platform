package gateway

import (
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
)

type embeddingRequest struct {
	Model string `json:"model"`
}

// embeddings exposes the authenticated llm-gateway embedding contract. The
// request is proxied verbatim so all OpenAI-compatible input shapes continue
// to work, while NexusFlow remains the owner of quota, trace and provider
// failover.
func (g *Gateway) embeddings(c *gin.Context) {
	if g.llm == nil {
		writeOpenAIError(c, http.StatusServiceUnavailable, "embedding gateway is not configured", "service_unavailable")
		return
	}
	c.Request.Body = http.MaxBytesReader(c.Writer, c.Request.Body, maxChatBodyBytes)
	raw, err := io.ReadAll(c.Request.Body)
	if err != nil {
		writeOpenAIError(c, http.StatusBadRequest, "read body: "+err.Error(), "invalid_request_error")
		return
	}
	var req embeddingRequest
	if err := json.Unmarshal(raw, &req); err != nil {
		writeOpenAIError(c, http.StatusBadRequest, "invalid json", "invalid_request_error")
		return
	}
	if strings.TrimSpace(req.Model) == "" {
		writeOpenAIError(c, http.StatusBadRequest, "model is required", "invalid_request_error")
		return
	}
	if !g.allowQuery(c) {
		return
	}
	started := time.Now()
	g.recordQuery(c)
	result := g.llm.embeddings(c.Writer, c.Request, raw)
	model := req.Model
	if g.llm.embeddingModel != "" {
		model = g.llm.embeddingModel
	}
	status := "success"
	if result.Status >= 400 || result.ErrorCode != "" {
		status = "error"
	}
	g.recordCapability(c, capability.Call{
		Capability:  capability.CapabilityLLM,
		Model:       model,
		Route:       "embedding",
		Status:      status,
		HTTPStatus:  result.Status,
		ErrorCode:   result.ErrorCode,
		LatencyMS:   time.Since(started).Milliseconds(),
		UsageSource: result.UsageSource,
	})
}
