package gateway

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"strconv"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

func (g *Gateway) listMemories(c *gin.Context) {
	if !g.requireRAG(c) {
		return
	}
	limit, err := strconv.Atoi(c.DefaultQuery("limit", "20"))
	if err != nil || limit < 1 || limit > 100 {
		c.JSON(http.StatusBadRequest, gin.H{"error": "limit must be between 1 and 100"})
		return
	}
	g.proxyMemory(c, http.MethodGet, "/v1/memories", nil, limit)
}

func (g *Gateway) searchMemories(c *gin.Context) {
	if !g.requireRAG(c) {
		return
	}
	body, ok := g.memoryBody(c)
	if !ok {
		return
	}
	var req map[string]any
	if err := json.Unmarshal(body, &req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid json"})
		return
	}
	if q, _ := req["query"].(string); q == "" {
		c.JSON(http.StatusBadRequest, gin.H{"error": "query is required"})
		return
	}
	body, _ = json.Marshal(req)
	g.proxyMemory(c, http.MethodPost, "/v1/memories/search", body, 0)
}

func (g *Gateway) extractMemories(c *gin.Context) {
	if !g.requireRAG(c) {
		return
	}
	body, ok := g.memoryBody(c)
	if !ok {
		return
	}
	var req map[string]any
	if err := json.Unmarshal(body, &req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid json"})
		return
	}
	messages, _ := req["messages"].([]any)
	if len(messages) == 0 {
		c.JSON(http.StatusBadRequest, gin.H{"error": "messages are required"})
		return
	}
	body, _ = json.Marshal(req)
	g.proxyMemory(c, http.MethodPost, "/v1/memories/extract", body, 0)
}

func (g *Gateway) deleteMemory(c *gin.Context) {
	if !g.requireRAG(c) {
		return
	}
	g.proxyMemory(c, http.MethodDelete, "/v1/memories/"+url.PathEscape(c.Param("id")), nil, 0)
}

func (g *Gateway) memoryBody(c *gin.Context) ([]byte, bool) {
	c.Request.Body = http.MaxBytesReader(c.Writer, c.Request.Body, maxChatBodyBytes)
	body, err := io.ReadAll(c.Request.Body)
	if err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "read body: " + err.Error()})
		return nil, false
	}
	var req map[string]any
	if err := json.Unmarshal(body, &req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid json"})
		return nil, false
	}
	p, _ := tenant.From(c.Request.Context())
	req["tenant_id"] = p.TenantID
	req["user_id"] = p.UserID
	if len(p.TenantID) == 0 || len(p.UserID) == 0 {
		c.JSON(http.StatusUnauthorized, gin.H{"error": "authenticated principal is required"})
		return nil, false
	}
	encoded, err := json.Marshal(req)
	if err != nil {
		c.JSON(http.StatusInternalServerError, gin.H{"error": "encode memory request"})
		return nil, false
	}
	return bytes.TrimSpace(encoded), true
}

func (g *Gateway) proxyMemory(c *gin.Context, method, path string, body []byte, limit int) {
	if method == http.MethodGet || method == http.MethodDelete {
		p, ok := tenant.From(c.Request.Context())
		if !ok || p.TenantID == "" || p.UserID == "" {
			c.JSON(http.StatusUnauthorized, gin.H{"error": "authenticated principal is required"})
			return
		}
		q := url.Values{}
		q.Set("tenant_id", p.TenantID)
		q.Set("user_id", p.UserID)
		if limit > 0 {
			q.Set("limit", strconv.Itoa(limit))
		}
		path += "?" + q.Encode()
	}
	g.proxyRAG(c, method, path, body)
}
