package gateway

import (
	"context"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/nexusflow/nexusflow/backend/internal/apikey"
	"github.com/nexusflow/nexusflow/backend/internal/platform/metrics"
	"github.com/nexusflow/nexusflow/backend/internal/ratelimit"
	"github.com/nexusflow/nexusflow/backend/internal/revocation"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

var replicaID = func() string {
	name, err := os.Hostname()
	if err != nil || strings.TrimSpace(name) == "" {
		return "unknown"
	}
	return name
}()

// Trace attaches a trace ID to every request and echoes it back.
func Trace() gin.HandlerFunc {
	return func(c *gin.Context) {
		traceID := c.GetHeader("X-Trace-ID")
		if traceID == "" {
			traceID = uuid.NewString()
		}
		c.Set("trace_id", traceID)
		c.Header("X-Trace-ID", traceID)
		c.Header("X-Replica-Id", replicaID)
		c.Next()
	}
}

// Metrics records request count and latency using the route pattern, keeping
// label cardinality bounded (no raw IDs or user ids).
func Metrics() gin.HandlerFunc {
	return func(c *gin.Context) {
		started := time.Now()
		c.Next()
		route := c.FullPath()
		if route == "" {
			route = "unmatched"
		}
		metrics.HTTPRequests.WithLabelValues(
			route, c.Request.Method, strconv.Itoa(c.Writer.Status()),
		).Inc()
		metrics.HTTPRequestDuration.WithLabelValues(
			route, c.Request.Method,
		).Observe(time.Since(started).Seconds())
	}
}

// AccessCookieName carries the access token when the console is embedded in
// the code_learning shell (same-origin iframe). Browsers attach it
// automatically; JavaScript can never read it.
const AccessCookieName = "nf_at"

// TokenValidator re-checks a locally parsed access token against the auth
// service (revocation + password generation). Returning false rejects the
// request with 401.
type TokenValidator func(ctx context.Context, accessToken string) bool

// passwordChangeAllowed is the only surface a forced-change user may reach.
func passwordChangeAllowed(method, path string) bool {
	switch {
	case method == http.MethodPost && path == "/v1/auth/change-password":
		return true
	case method == http.MethodPost && path == "/v1/auth/logout":
		return true
	case method == http.MethodGet && path == "/v1/me":
		return true
	}
	return false
}

// Auth validates the bearer credential (or nf_at cookie) and injects the tenant
// principal into the context. A token starting with the API-key prefix is
// resolved against the key store; everything else is verified as a JWT. A nil
// key store, blacklist or validator disables that check.
func Auth(
	secret string, allowAnonymous bool, blacklist revocation.Blacklist,
	keys apikey.Store, validate TokenValidator,
) gin.HandlerFunc {
	return authWithVerifier(
		func(raw, expected string) (tenant.TokenInfo, error) {
			return tenant.ParseTokenInfo(secret, raw, expected)
		},
		allowAnonymous, blacklist, keys, validate,
	)
}

func authWithVerifier(
	parse func(raw, expected string) (tenant.TokenInfo, error),
	allowAnonymous bool, blacklist revocation.Blacklist,
	keys apikey.Store, validate TokenValidator,
) gin.HandlerFunc {
	return func(c *gin.Context) {
		raw := bearerToken(c.GetHeader("Authorization"))
		fromCookie := false
		if raw == "" {
			if cookie, err := c.Cookie(AccessCookieName); err == nil {
				raw = cookie
				fromCookie = true
			}
		}
		// Cookie credentials are ambient: unsafe methods must come from the
		// same origin, otherwise a third-party page could forge admin writes.
		if fromCookie && unsafeMethod(c.Request.Method) && !sameOriginRequest(c) {
			c.AbortWithStatusJSON(http.StatusForbidden, gin.H{
				"error": "cross-site cookie request rejected",
			})
			return
		}
		if raw == "" {
			if !allowAnonymous {
				c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{"error": "missing bearer token"})
				return
			}
			// Anonymous callers keep read-only access: they may search and use
			// retrieval-backed chat, but never manage files, users or roles.
			p := tenant.Principal{
				TenantID:    "default",
				UserID:      "anonymous",
				Roles:       []string{"reader"},
				Permissions: []string{"search:use", "kb:read"},
			}
			c.Request = c.Request.WithContext(tenant.With(c.Request.Context(), p))
			c.Next()
			return
		}

		if keys != nil && apikey.LooksLike(raw) {
			key, err := keys.FindByHash(c.Request.Context(), apikey.Hash(raw))
			if err != nil {
				c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{"error": "invalid api key"})
				return
			}
			if key.Status != apikey.StatusActive {
				c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{"error": "api key is not active"})
				return
			}
			if key.Expired(time.Now()) {
				c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{"error": "api key expired"})
				return
			}
			ctx := tenant.With(c.Request.Context(), key.Principal())
			ctx = apikey.With(ctx, key)
			c.Request = c.Request.WithContext(ctx)
			// Usage bookkeeping must not delay the request or be cancelled with it.
			go func(id, tenantID string) {
				touchCtx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
				defer cancel()
				_ = keys.Touch(touchCtx, tenantID, id, time.Now().UTC())
			}(key.ID, key.TenantID)
			c.Next()
			return
		}

		info, err := parse(raw, tenant.TokenTypeAccess)
		if err != nil {
			c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{"error": "invalid token"})
			return
		}
		revoked, revokeErr := revocation.CheckDetailed(
			c.Request.Context(), blacklist, info.ID,
		)
		if revokeErr != nil {
			// Revocation is an authentication fact. If it cannot be checked,
			// no JWT-protected business request may proceed.
			c.AbortWithStatusJSON(http.StatusServiceUnavailable, gin.H{
				"error": "token revocation service unavailable",
			})
			return
		}
		if revoked {
			c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{"error": "token revoked"})
			return
		}
		if info.MustChangePassword &&
			!passwordChangeAllowed(c.Request.Method, c.Request.URL.Path) {
			c.AbortWithStatusJSON(http.StatusForbidden, gin.H{
				"error":   "PASSWORD_CHANGE_REQUIRED",
				"message": "请先修改初始密码",
			})
			return
		}
		// Double insurance against a password change / admin reset: the claim
		// generation must still match the stored pwd_version.
		if validate != nil && !validate(c.Request.Context(), raw) {
			c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{
				"error": "PASSWORD_CHANGED",
			})
			return
		}
		c.Request = c.Request.WithContext(tenant.With(c.Request.Context(), info.Principal))
		c.Next()
	}
}

func (g *Gateway) authMiddleware() gin.HandlerFunc {
	return authWithVerifier(
		g.parseTokenInfo, g.allowAnon, g.blacklist, g.apiKeys, g.validateAccessToken,
	)
}

// bearerToken extracts the credentials from an Authorization header.
func bearerToken(header string) string {
	return strings.TrimSpace(strings.TrimPrefix(header, "Bearer "))
}

// RequirePermission gates a route on a permission key carried by the caller's
// JWT. The wildcard "*" satisfies every requirement.
func RequirePermission(perm string) gin.HandlerFunc {
	return func(c *gin.Context) {
		p, _ := tenant.From(c.Request.Context())
		if !tenant.HasPermission(p, perm) {
			c.AbortWithStatusJSON(http.StatusForbidden, gin.H{"error": "forbidden: requires " + perm})
			return
		}
		c.Next()
	}
}

// RequireAnyPermission admits callers holding at least one of the keys. It
// keeps the OpenAI-compatible endpoint usable by both API keys
// (chat:completions) and console users (search:use).
func RequireAnyPermission(perms ...string) gin.HandlerFunc {
	return func(c *gin.Context) {
		p, _ := tenant.From(c.Request.Context())
		for _, perm := range perms {
			if tenant.HasPermission(p, perm) {
				c.Next()
				return
			}
		}
		c.AbortWithStatusJSON(http.StatusForbidden, gin.H{
			"error": "forbidden: requires one of " + strings.Join(perms, ", "),
		})
	}
}

// unsafeMethod reports whether the method can change server state.
func unsafeMethod(method string) bool {
	switch method {
	case http.MethodPost, http.MethodPut, http.MethodPatch, http.MethodDelete:
		return true
	}
	return false
}

// sameOriginRequest applies the CSRF check for cookie-authenticated writes.
// Browsers always send Origin on cross-site POST; Sec-Fetch-Site is the
// fallback when Origin is absent. Non-browser clients (curl, tests) send
// neither and remain allowed, since they must supply the cookie explicitly.
func sameOriginRequest(c *gin.Context) bool {
	if origin := strings.TrimSpace(c.GetHeader("Origin")); origin != "" {
		parsed, err := url.Parse(origin)
		if err != nil {
			return false
		}
		return strings.EqualFold(parsed.Host, c.Request.Host)
	}
	if site := strings.ToLower(strings.TrimSpace(c.GetHeader("Sec-Fetch-Site"))); site != "" {
		return site == "same-origin"
	}
	return true
}

// apiKeyRateLimit enforces the per-key requests-per-minute budget recorded on
// api_keys.rate_limit_rpm. JWT callers are handled by rateLimit instead.
func (g *Gateway) apiKeyRateLimit() gin.HandlerFunc {
	return func(c *gin.Context) {
		key, ok := apikey.From(c.Request.Context())
		if !ok || key.RateLimitRPM <= 0 {
			c.Next()
			return
		}

		burst := key.RateLimitRPM / 6
		if burst < 1 {
			burst = 1
		}
		result, err := g.rateLimiter.Allow(
			c.Request.Context(),
			"api-key:"+key.ID,
			float64(key.RateLimitRPM)/60.0,
			burst,
		)
		if err != nil {
			c.AbortWithStatusJSON(http.StatusServiceUnavailable, gin.H{
				"error": gin.H{
					"message": "api key rate limit service unavailable",
					"type":    "service_unavailable",
					"code":    "rate_limit_unavailable",
				},
			})
			return
		}
		if !result.Allowed {
			setRetryAfter(c, result.RetryAfter)
			c.AbortWithStatusJSON(http.StatusTooManyRequests, gin.H{
				"error": gin.H{
					"message": "api key rate limit exceeded",
					"type":    "rate_limit_error",
					"code":    "rate_limit_exceeded",
				},
			})
			return
		}
		c.Next()
	}
}

// rateLimit applies a per-tenant token bucket at the gateway edge.
func (g *Gateway) rateLimit(rps float64, burst int) gin.HandlerFunc {
	return func(c *gin.Context) {
		p, _ := tenant.From(c.Request.Context())
		key := p.TenantID
		if key == "" {
			key = "default"
		}

		result, err := g.rateLimiter.Allow(
			c.Request.Context(), "tenant:"+key, rps, burst,
		)
		if err != nil {
			c.AbortWithStatusJSON(http.StatusServiceUnavailable, gin.H{
				"error": "rate limit service unavailable",
			})
			return
		}
		if !result.Allowed {
			setRetryAfter(c, result.RetryAfter)
			c.AbortWithStatusJSON(http.StatusTooManyRequests, gin.H{"error": "rate limit exceeded"})
			return
		}
		c.Next()
	}
}

func setRetryAfter(c *gin.Context, delay time.Duration) {
	if delay <= 0 {
		delay = time.Second
	}
	seconds := int64((delay + time.Second - 1) / time.Second)
	c.Header("Retry-After", strconv.FormatInt(max(seconds, 1), 10))
}

func max(a, b int64) int64 {
	if a > b {
		return a
	}
	return b
}

var _ ratelimit.Limiter = (*ratelimit.MemoryLimiter)(nil)
