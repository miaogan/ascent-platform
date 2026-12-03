package ratelimit

import (
	"context"
	"fmt"
	"os"
	"testing"
	"time"
)

func TestRedisLimiterSharesBudgetAcrossInstances(t *testing.T) {
	addr := os.Getenv("REDIS_TEST_ADDR")
	if addr == "" {
		t.Skip("set REDIS_TEST_ADDR to run the Redis rate-limit test")
	}
	prefix := fmt.Sprintf("nexusflow:test:ratelimit:%d", time.Now().UnixNano())
	first, err := NewRedis(addr, prefix)
	if err != nil {
		t.Fatal(err)
	}
	defer first.Close()
	second, err := NewRedis(addr, prefix)
	if err != nil {
		t.Fatal(err)
	}
	defer second.Close()
	defer first.client.Del(context.Background(), prefix+":tenant:shared")

	results := make([]Result, 0, 4)
	for _, limiter := range []*RedisLimiter{first, second, first, second} {
		result, err := limiter.Allow(context.Background(), "tenant:shared", 1, 2)
		if err != nil {
			t.Fatal(err)
		}
		results = append(results, result)
	}
	if !results[0].Allowed || !results[1].Allowed {
		t.Fatalf("two shared tokens should be admitted: %+v", results[:2])
	}
	if results[2].Allowed || results[3].Allowed {
		t.Fatalf("the third and fourth reservations must share the exhausted bucket: %+v", results)
	}
	if results[2].RetryAfter <= 0 || results[3].RetryAfter <= 0 {
		t.Fatalf("rejections must carry a retry delay: %+v", results)
	}
}
