package ratelimit

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/redis/go-redis/v9"
)

const redisIOTimeout = time.Second

// redisTokenBucket is executed inside Redis. Redis TIME is the only clock, so
// replicas with slightly different wall clocks still share one bucket.
//
// KEYS[1] = bucket hash
// ARGV[1] = tokens per second
// ARGV[2] = burst
//
// Returns {allowed, retry_after_ms}.
const redisTokenBucket = `
local key = KEYS[1]
local rate = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
local state = redis.call('HMGET', key, 'tokens', 'updated_ms')
local tokens = tonumber(state[1])
local updated = tonumber(state[2])
if tokens == nil then
  tokens = burst
  updated = now
end
if now < updated then
  updated = now
end
local elapsed = math.max(0, now - updated)
tokens = math.min(burst, tokens + (elapsed / 1000.0) * rate)
local allowed = 0
local retry = 0
if tokens >= 1 then
  tokens = tokens - 1
  allowed = 1
else
  retry = math.max(1, math.ceil(((1 - tokens) / rate) * 1000))
end
redis.call('HSET', key, 'tokens', tokens, 'updated_ms', now)
local ttl = math.max(1000, math.ceil((burst / rate) * 1000) + 60000)
redis.call('PEXPIRE', key, ttl)
return {allowed, retry}
`

// RedisLimiter stores each bucket as a Redis hash and updates it with one Lua
// script. A stalled or unavailable Redis is returned to the HTTP middleware so
// security-sensitive traffic can fail closed instead of reverting to one local
// limiter per replica.
type RedisLimiter struct {
	client *redis.Client
	prefix string
}

func NewRedis(addr, prefix string) (*RedisLimiter, error) {
	if strings.TrimSpace(addr) == "" {
		return nil, errors.New("ratelimit: redis address is empty")
	}
	if strings.TrimSpace(prefix) == "" {
		prefix = "nexusflow:ratelimit"
	}
	client := redis.NewClient(&redis.Options{
		Addr:         addr,
		DialTimeout:  redisIOTimeout,
		ReadTimeout:  redisIOTimeout,
		WriteTimeout: redisIOTimeout,
		MaxRetries:   -1,
	})
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := client.Ping(ctx).Err(); err != nil {
		_ = client.Close()
		return nil, err
	}
	return &RedisLimiter{client: client, prefix: strings.TrimRight(prefix, ":")}, nil
}

func (r *RedisLimiter) Allow(
	ctx context.Context, bucket string, tokensPerSecond float64, burst int,
) (Result, error) {
	if strings.TrimSpace(bucket) == "" {
		return Result{}, errors.New("ratelimit: bucket is empty")
	}
	if burst < 1 {
		burst = 1
	}
	if tokensPerSecond <= 0 {
		tokensPerSecond = 1.0 / 60.0
	}
	key := r.prefix + ":" + bucket
	raw, err := r.client.Eval(
		ctx, redisTokenBucket, []string{key}, tokensPerSecond, burst,
	).Result()
	if err != nil {
		return Result{}, err
	}
	values, ok := raw.([]any)
	if !ok || len(values) < 2 {
		return Result{}, fmt.Errorf("ratelimit: unexpected redis result %T", raw)
	}
	allowed, ok := redisInt(values[0])
	if !ok {
		return Result{}, fmt.Errorf("ratelimit: invalid allowed result")
	}
	retryMS, ok := redisInt(values[1])
	if !ok {
		return Result{}, fmt.Errorf("ratelimit: invalid retry result")
	}
	return Result{
		Allowed:    allowed == 1,
		RetryAfter: time.Duration(retryMS) * time.Millisecond,
	}, nil
}

func redisInt(value any) (int64, bool) {
	switch n := value.(type) {
	case int64:
		return n, true
	case int:
		return int64(n), true
	case string:
		var parsed int64
		_, err := fmt.Sscan(n, &parsed)
		return parsed, err == nil
	default:
		return 0, false
	}
}

func (r *RedisLimiter) Close() error {
	return r.client.Close()
}
