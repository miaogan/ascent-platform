package speech

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/redis/go-redis/v9"
)

// RequestQuota reserves one billable speech request for a tenant. Implementations
// must fail closed when their shared counter cannot be read or updated.
type RequestQuota interface {
	Allow(ctx context.Context, tenantID string) (bool, error)
	Close() error
}

type UnlimitedQuota struct{}

func (UnlimitedQuota) Allow(context.Context, string) (bool, error) { return true, nil }
func (UnlimitedQuota) Close() error                                { return nil }

// NewRequestQuota returns an in-process quota for tests/single-node development
// or a Redis atomic monthly request quota for replicated deployments.
func NewRequestQuota(driver, redisAddr, prefix string, monthlyLimit int64) (RequestQuota, error) {
	if monthlyLimit <= 0 {
		return UnlimitedQuota{}, nil
	}
	switch strings.ToLower(strings.TrimSpace(driver)) {
	case "", "memory":
		return NewMemoryQuota(monthlyLimit), nil
	case "redis":
		return NewRedisQuota(redisAddr, prefix, monthlyLimit)
	default:
		return nil, fmt.Errorf("speech: unsupported quota driver %q", driver)
	}
}

type MemoryQuota struct {
	mu           sync.Mutex
	monthlyLimit int64
	month        string
	counts       map[string]int64
}

func NewMemoryQuota(monthlyLimit int64) *MemoryQuota {
	return &MemoryQuota{monthlyLimit: monthlyLimit, counts: map[string]int64{}}
}

func (q *MemoryQuota) Allow(_ context.Context, tenantID string) (bool, error) {
	if strings.TrimSpace(tenantID) == "" {
		return false, errors.New("speech: tenant is required for quota")
	}
	q.mu.Lock()
	defer q.mu.Unlock()
	month := quotaMonth(time.Now().UTC())
	if q.month != month {
		q.month = month
		q.counts = map[string]int64{}
	}
	if q.counts[tenantID] >= q.monthlyLimit {
		return false, nil
	}
	q.counts[tenantID]++
	return true, nil
}

func (q *MemoryQuota) Close() error { return nil }

type RedisQuota struct {
	client       *redis.Client
	prefix       string
	monthlyLimit int64
}

var redisQuotaScript = redis.NewScript(`
local current = redis.call("INCR", KEYS[1])
if current > tonumber(ARGV[1]) then
  redis.call("DECR", KEYS[1])
  return 0
end
if current == 1 then
  redis.call("PEXPIREAT", KEYS[1], ARGV[2])
end
return 1
`)

func NewRedisQuota(addr, prefix string, monthlyLimit int64) (*RedisQuota, error) {
	client := redis.NewClient(&redis.Options{Addr: strings.TrimSpace(addr)})
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	if err := client.Ping(ctx).Err(); err != nil {
		_ = client.Close()
		return nil, fmt.Errorf("speech: connect redis quota: %w", err)
	}
	if strings.TrimSpace(prefix) == "" {
		prefix = "nexusflow:speech:quota"
	}
	return &RedisQuota{
		client: client, prefix: strings.TrimRight(prefix, ":"), monthlyLimit: monthlyLimit,
	}, nil
}

func (q *RedisQuota) Allow(ctx context.Context, tenantID string) (bool, error) {
	if strings.TrimSpace(tenantID) == "" {
		return false, errors.New("speech: tenant is required for quota")
	}
	now := time.Now().UTC()
	key := q.prefix + ":" + tenantID + ":" + quotaMonth(now)
	expiry := nextMonth(now).Add(24 * time.Hour).UnixMilli()
	result, err := redisQuotaScript.Run(
		ctx, q.client, []string{key}, q.monthlyLimit, expiry,
	).Int()
	if err != nil {
		return false, fmt.Errorf("speech: reserve quota: %w", err)
	}
	return result == 1, nil
}

func (q *RedisQuota) Close() error { return q.client.Close() }

func quotaMonth(now time.Time) string {
	return now.Format("2006-01")
}

func nextMonth(now time.Time) time.Time {
	return time.Date(now.Year(), now.Month()+1, 1, 0, 0, 0, 0, time.UTC)
}
