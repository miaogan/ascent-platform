package gateway

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/ratelimit"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

type failingLimiter struct{}

func (failingLimiter) Allow(
	context.Context, string, float64, int,
) (ratelimit.Result, error) {
	return ratelimit.Result{}, errors.New("redis unavailable")
}

type rejectingLimiter struct{}

func (rejectingLimiter) Allow(
	context.Context, string, float64, int,
) (ratelimit.Result, error) {
	return ratelimit.Result{Allowed: false, RetryAfter: 1500 * time.Millisecond}, nil
}

func TestTenantRateLimitFailsClosedWhenSharedStoreIsUnavailable(t *testing.T) {
	gin.SetMode(gin.TestMode)
	g := &Gateway{rateLimiter: failingLimiter{}}
	engine := gin.New()
	engine.Use(func(c *gin.Context) {
		c.Request = c.Request.WithContext(tenant.With(
			c.Request.Context(), tenant.Principal{TenantID: "code_learning"},
		))
		c.Next()
	})
	engine.GET("/limited", g.rateLimit(50, 100), func(c *gin.Context) {
		c.Status(http.StatusOK)
	})

	response := httptest.NewRecorder()
	engine.ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/limited", nil))

	if response.Code != http.StatusServiceUnavailable {
		t.Fatalf("status = %d, want 503", response.Code)
	}
	if !strings.Contains(response.Body.String(), "rate limit service unavailable") {
		t.Fatalf("body = %q", response.Body.String())
	}
}

func TestTenantRateLimitReturnsRetryAfter(t *testing.T) {
	gin.SetMode(gin.TestMode)
	g := &Gateway{rateLimiter: rejectingLimiter{}}
	engine := gin.New()
	engine.Use(func(c *gin.Context) {
		c.Request = c.Request.WithContext(tenant.With(
			c.Request.Context(), tenant.Principal{TenantID: "code_learning"},
		))
		c.Next()
	})
	engine.GET("/limited", g.rateLimit(50, 100), func(c *gin.Context) {
		c.Status(http.StatusOK)
	})

	response := httptest.NewRecorder()
	engine.ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/limited", nil))

	if response.Code != http.StatusTooManyRequests {
		t.Fatalf("status = %d, want 429", response.Code)
	}
	if got := response.Header().Get("Retry-After"); got != "2" {
		t.Fatalf("Retry-After = %q, want 2", got)
	}
}
