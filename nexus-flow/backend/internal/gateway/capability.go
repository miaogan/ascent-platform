package gateway

import (
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
	"github.com/nexusflow/nexusflow/backend/internal/platform/metrics"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

// recordCapability persists one platform call. Tenant/user/trace are filled
// from the request principal so handlers only supply the capability-specific
// facts. A recording failure must never affect the caller's response.
func (g *Gateway) recordCapability(c *gin.Context, call capability.Call) {
	if g.capabilityUsage == nil {
		return
	}
	p, _ := tenant.From(c.Request.Context())
	if call.TenantID == "" {
		call.TenantID = p.TenantID
	}
	if call.UserID == "" {
		call.UserID = p.UserID
	}
	if call.TraceID == "" {
		call.TraceID = c.GetString("trace_id")
	}
	if call.CreatedAt.IsZero() {
		call.CreatedAt = time.Now().UTC()
	}
	if call.Status == "" {
		if call.HTTPStatus >= 400 {
			call.Status = "error"
		} else {
			call.Status = "success"
		}
	}
	if call.UsageSource == "" {
		call.UsageSource = capability.UsageSourceMissing
	}
	route := call.Route
	if route == "" {
		route = "unknown"
	}
	metrics.CapabilityCalls.WithLabelValues(call.Capability, route, call.Status).Inc()
	metrics.CapabilityLatency.WithLabelValues(call.Capability).
		Observe(float64(call.LatencyMS) / 1000)
	if err := g.capabilityUsage.Record(c.Request.Context(), call); err != nil {
		g.logger.Warn("record capability call failed",
			"capability", call.Capability, "error", err)
	}
}

// capabilityFilter reads the shared ?days / ?user_id / ?capability query
// parameters. tenantID is always pinned to the caller's tenant.
func capabilityFilter(c *gin.Context, tenantID string) capability.Filter {
	filter := capability.Filter{TenantID: tenantID}
	if raw := strings.TrimSpace(c.Query("days")); raw != "" {
		if days, err := strconv.Atoi(raw); err == nil {
			filter.Days = days
		}
	}
	filter.UserID = strings.TrimSpace(c.Query("user_id"))
	filter.Capability = strings.TrimSpace(c.Query("capability"))
	if raw := strings.TrimSpace(c.Query("limit")); raw != "" {
		if limit, err := strconv.Atoi(raw); err == nil {
			filter.Limit = limit
		}
	}
	return filter
}

// capabilityUsageMe reports the caller's own token/latency/error aggregate.
func (g *Gateway) capabilityUsageMe(c *gin.Context) {
	if g.capabilityUsage == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "capability usage not configured"})
		return
	}
	p, _ := tenant.From(c.Request.Context())
	filter := capabilityFilter(c, p.TenantID)
	filter.UserID = p.UserID
	summary, err := g.capabilityUsage.Usage(c.Request.Context(), filter)
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"error": "usage unavailable: " + err.Error()})
		return
	}
	c.JSON(http.StatusOK, gin.H{"usage": summary})
}

// capabilityCalls lists raw call records for auditing (tenant-scoped).
func (g *Gateway) capabilityCalls(c *gin.Context) {
	if g.capabilityUsage == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "capability usage not configured"})
		return
	}
	p, _ := tenant.From(c.Request.Context())
	filter := capabilityFilter(c, p.TenantID)
	calls, err := g.capabilityUsage.Calls(c.Request.Context(), filter)
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"error": "capability calls unavailable: " + err.Error()})
		return
	}
	c.JSON(http.StatusOK, gin.H{"calls": calls})
}

// capabilityCallsMe lists only the caller's records. Students have usage:read
// but intentionally lack trace:read, so the evaluation page cannot use the
// tenant-wide audit endpoint.
func (g *Gateway) capabilityCallsMe(c *gin.Context) {
	if g.capabilityUsage == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "capability usage not configured"})
		return
	}
	p, _ := tenant.From(c.Request.Context())
	filter := capabilityFilter(c, p.TenantID)
	filter.UserID = p.UserID
	calls, err := g.capabilityUsage.Calls(c.Request.Context(), filter)
	if err != nil {
		c.JSON(http.StatusBadGateway, gin.H{"error": "capability calls unavailable: " + err.Error()})
		return
	}
	c.JSON(http.StatusOK, gin.H{"calls": calls})
}

// listModels relays the llm-gateway model aliases so clients can discover what
// the platform currently routes to.
func (g *Gateway) listModels(c *gin.Context) {
	if g.llm == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "llm gateway not configured"})
		return
	}
	if err := g.llm.models(c.Writer, c.Request); err != nil {
		g.logger.Warn("llm models unavailable", "error", err)
		c.JSON(http.StatusBadGateway, gin.H{"error": "llm gateway unavailable"})
	}
}
