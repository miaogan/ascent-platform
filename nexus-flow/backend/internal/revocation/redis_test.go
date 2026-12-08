package revocation

import "testing"

func TestRedisOptionsFailFast(t *testing.T) {
	options := redisOptions("redis:6379")
	if options.DialTimeout != redisIOTimeout ||
		options.ReadTimeout != redisIOTimeout ||
		options.WriteTimeout != redisIOTimeout {
		t.Fatalf("timeouts = dial:%s read:%s write:%s", options.DialTimeout, options.ReadTimeout, options.WriteTimeout)
	}
	if options.MaxRetries != -1 {
		t.Fatalf("MaxRetries = %d, want -1", options.MaxRetries)
	}
}
