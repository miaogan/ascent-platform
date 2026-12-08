package gateway

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/apikey"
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
	p, ok := g.effectivePrincipal(c)
	if !ok {
		c.JSON(http.StatusUnauthorized, gin.H{"error": "authenticated principal is required"})
		return
	}
	scope, ok := validateMemoryScope(c, p, nil)
	if !ok {
		return
	}
	c.Set("memory_scope", scope)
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
	p, ok := g.effectivePrincipal(c)
	if !ok {
		c.JSON(http.StatusUnauthorized, gin.H{"error": "authenticated principal is required"})
		return
	}
	scope, ok := validateMemoryScope(c, p, req["scope"])
	if !ok {
		return
	}
	req["tenant_id"] = p.TenantID
	req["user_id"] = p.UserID
	req["scope"] = scope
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
	p, ok := g.effectivePrincipal(c)
	if !ok {
		c.JSON(http.StatusUnauthorized, gin.H{"error": "authenticated principal is required"})
		return
	}
	scope, ok := validateMemoryScope(c, p, req["scope"])
	if !ok {
		return
	}
	req["tenant_id"] = p.TenantID
	req["user_id"] = p.UserID
	req["scope"] = scope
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
	p, ok := g.effectivePrincipal(c)
	if !ok {
		c.JSON(http.StatusUnauthorized, gin.H{"error": "authenticated principal is required"})
		return nil, false
	}
	req["tenant_id"] = p.TenantID
	req["user_id"] = p.UserID
	encoded, err := json.Marshal(req)
	if err != nil {
		c.JSON(http.StatusInternalServerError, gin.H{"error": "encode memory request"})
		return nil, false
	}
	return bytes.TrimSpace(encoded), true
}

func (g *Gateway) proxyMemory(c *gin.Context, method, path string, body []byte, limit int) {
	if method == http.MethodGet || method == http.MethodDelete {
		p, ok := g.effectivePrincipal(c)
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
		if scope, exists := c.Get("memory_scope"); exists {
			if values, ok := scope.(map[string]any); ok {
				for _, key := range []string{
					"account_id", "persona_id", "team_id", "profile",
				} {
					if value, _ := values[key].(string); value != "" {
						q.Set(key, value)
					}
				}
				q.Set("shareable", strconv.FormatBool(values["shareable"] == true))
			}
		}
		path += "?" + q.Encode()
	}
	g.proxyRAG(c, method, path, body)
}

// effectivePrincipal permits an API-key integration to name the end user it is
// acting for. JWT callers may not switch identity through a header.
func (g *Gateway) effectivePrincipal(c *gin.Context) (tenant.Principal, bool) {
	p, ok := tenant.From(c.Request.Context())
	if !ok || p.TenantID == "" || p.UserID == "" {
		return tenant.Principal{}, false
	}
	if _, ok := apikey.From(c.Request.Context()); !ok {
		return p, true
	}
	userID := strings.TrimSpace(c.GetHeader("X-User-ID"))
	if userID == "" {
		return p, true
	}
	if len(userID) > 128 {
		c.JSON(http.StatusBadRequest, gin.H{"error": "X-User-ID is too long"})
		return tenant.Principal{}, false
	}
	p.UserID = userID
	return p, true
}

// validateMemoryScope fills defaults and rejects attempts to widen the
// authenticated account boundary through request metadata.
func validateMemoryScope(
	c *gin.Context,
	p tenant.Principal,
	raw any,
) (map[string]any, bool) {
	scope := map[string]any{}
	if values, ok := raw.(map[string]any); ok {
		for key, value := range values {
			scope[key] = value
		}
	}
	readString := func(key, fallback string, max int) (string, bool) {
		value, exists := scope[key]
		if !exists || value == nil {
			if q := strings.TrimSpace(c.Query(key)); q != "" {
				value = q
			} else {
				return fallback, true
			}
		}
		text, ok := value.(string)
		if !ok || (max > 0 && len(text) > max) {
			c.JSON(http.StatusBadRequest, gin.H{"error": "invalid scope." + key})
			return "", false
		}
		text = strings.TrimSpace(text)
		if text == "" {
			text = fallback
		}
		return text, true
	}

	accountID, ok := readString("account_id", p.UserID, 128)
	if !ok {
		return nil, false
	}
	if accountID != p.UserID {
		c.JSON(http.StatusForbidden, gin.H{"error": "scope.account_id does not match the delegated user"})
		return nil, false
	}
	personaID, ok := readString("persona_id", "_default", 128)
	if !ok {
		return nil, false
	}
	teamID, ok := readString("team_id", "_default", 128)
	if !ok {
		return nil, false
	}
	profile, ok := readString("profile", "private", 16)
	if !ok {
		return nil, false
	}
	if profile != "private" && profile != "public" {
		c.JSON(http.StatusBadRequest, gin.H{"error": "scope.profile must be private or public"})
		return nil, false
	}

	shareable := false
	if value, exists := scope["shareable"]; exists {
		flag, ok := value.(bool)
		if !ok {
			c.JSON(http.StatusBadRequest, gin.H{"error": "scope.shareable must be boolean"})
			return nil, false
		}
		shareable = flag
	} else if value := c.Query("shareable"); value != "" {
		flag, err := strconv.ParseBool(value)
		if err != nil {
			c.JSON(http.StatusBadRequest, gin.H{"error": "scope.shareable must be boolean"})
			return nil, false
		}
		shareable = flag
	}

	return map[string]any{
		"account_id": accountID,
		"persona_id": personaID,
		"team_id":    teamID,
		"profile":    profile,
		"shareable":  shareable,
	}, true
}
