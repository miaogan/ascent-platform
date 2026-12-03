package gateway

import (
	"errors"
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/speech"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

func (g *Gateway) speechTranscribe(c *gin.Context) {
	if g.speech == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.APIError(
			speech.CodeCapabilityUnavailable, "speech service is not configured", true,
			http.StatusServiceUnavailable)})
		return
	}
	var body speech.ASRRequest
	if err := c.ShouldBindJSON(&body); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.APIError(
			speech.CodeInvalidRequest, "invalid JSON request", false, http.StatusBadRequest)})
		return
	}
	body.AssetID = strings.TrimSpace(body.AssetID)
	if body.AssetID == "" {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.APIError(
			speech.CodeInvalidRequest, "asset_id is required", false, http.StatusBadRequest)})
		return
	}
	p, _ := tenant.From(c.Request.Context())
	meta := speech.Meta{
		TenantID: p.TenantID, UserID: p.UserID,
		TraceID: c.GetString("trace_id"), RequestID: c.GetHeader("x-request-id"),
	}
	out, err := g.speech.Transcribe(c.Request.Context(), meta, body)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, out)
}

func (g *Gateway) speechSynthesize(c *gin.Context) {
	if g.speech == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.APIError(
			speech.CodeCapabilityUnavailable, "speech service is not configured", true,
			http.StatusServiceUnavailable)})
		return
	}
	var body speech.TTSRequest
	if err := c.ShouldBindJSON(&body); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.APIError(
			speech.CodeInvalidRequest, "invalid JSON request", false, http.StatusBadRequest)})
		return
	}
	if strings.TrimSpace(body.Text) == "" {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.APIError(
			speech.CodeInvalidRequest, "text is required", false, http.StatusBadRequest)})
		return
	}
	p, _ := tenant.From(c.Request.Context())
	meta := speech.Meta{
		TenantID: p.TenantID, UserID: p.UserID,
		TraceID: c.GetString("trace_id"), RequestID: c.GetHeader("x-request-id"),
	}
	out, err := g.speech.Synthesize(c.Request.Context(), meta, body)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, out)
}

func writeGatewaySpeechError(c *gin.Context, err error) {
	var se *speech.Error
	if !errors.As(err, &se) {
		se = speech.Unavailable("speech capability is unavailable")
	}
	status := se.HTTP
	if status <= 0 {
		status = http.StatusServiceUnavailable
	}
	se.TraceID = c.GetString("trace_id")
	c.JSON(status, gin.H{"error": se})
}
