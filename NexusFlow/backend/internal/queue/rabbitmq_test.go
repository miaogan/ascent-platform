package queue

import "testing"

func TestDeliveryRetryLimitDeadLettersOnlyAfterFiveFailures(t *testing.T) {
	for retries := 0; retries < maxDeliveryRetries; retries++ {
		if shouldDeadLetter(retries) {
			t.Fatalf("retry %d dead-lettered before the configured limit", retries)
		}
	}
	for retries := maxDeliveryRetries; retries <= maxDeliveryRetries+2; retries++ {
		if !shouldDeadLetter(retries) {
			t.Fatalf("retry %d was not dead-lettered", retries)
		}
	}
}

func TestRetryCountReadsAMQPHeaderTypes(t *testing.T) {
	for _, value := range []any{int32(3), int64(3), 3, float64(3)} {
		if got := retryCount(value); got != 3 {
			t.Fatalf("retryCount(%T) = %d, want 3", value, got)
		}
	}
	if got := retryCount(nil); got != 0 {
		t.Fatalf("retryCount(nil) = %d, want 0", got)
	}
}
