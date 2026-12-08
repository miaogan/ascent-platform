package ratelimit

import (
	"context"
	"sync"
	"time"

	"golang.org/x/time/rate"
)

// Result is the decision for one token-bucket reservation.
type Result struct {
	Allowed    bool
	RetryAfter time.Duration
}

// Limiter consumes one token from the named bucket. Implementations that share
// state across replicas must make the read-modify-write operation atomic.
type Limiter interface {
	Allow(ctx context.Context, bucket string, tokensPerSecond float64, burst int) (Result, error)
}

// MemoryLimiter keeps the documented development behavior. Production and the
// local HA harness use NewRedis so the budget is shared by every gateway pod.
type MemoryLimiter struct {
	mu       sync.Mutex
	limiters map[string]*rate.Limiter
	now      func() time.Time
}

func NewMemory() *MemoryLimiter {
	return &MemoryLimiter{
		limiters: make(map[string]*rate.Limiter),
		now:      time.Now,
	}
}

func (m *MemoryLimiter) Allow(
	_ context.Context, bucket string, tokensPerSecond float64, burst int,
) (Result, error) {
	if burst < 1 {
		burst = 1
	}
	if tokensPerSecond <= 0 {
		tokensPerSecond = 1.0 / 60.0
	}

	m.mu.Lock()
	limiter := m.limiters[bucket]
	if limiter == nil {
		limiter = rate.NewLimiter(rate.Limit(tokensPerSecond), burst)
		m.limiters[bucket] = limiter
	}
	now := m.now()
	reservation := limiter.ReserveN(now, 1)
	m.mu.Unlock()

	if !reservation.OK() {
		return Result{Allowed: false, RetryAfter: time.Second}, nil
	}
	delay := reservation.DelayFrom(now)
	if delay > 0 {
		reservation.CancelAt(now)
		return Result{Allowed: false, RetryAfter: delay}, nil
	}
	return Result{Allowed: true}, nil
}
