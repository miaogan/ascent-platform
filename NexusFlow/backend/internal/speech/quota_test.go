package speech

import (
	"context"
	"testing"
)

func TestMemoryQuotaRejectsAfterMonthlyLimit(t *testing.T) {
	quota := NewMemoryQuota(1)
	ok, err := quota.Allow(context.Background(), "t1")
	if err != nil || !ok {
		t.Fatalf("first quota reserve = %v %v", ok, err)
	}
	ok, err = quota.Allow(context.Background(), "t1")
	if err != nil || ok {
		t.Fatalf("second quota reserve = %v %v, want rejected", ok, err)
	}
	ok, err = quota.Allow(context.Background(), "t2")
	if err != nil || !ok {
		t.Fatalf("other tenant quota = %v %v, want allowed", ok, err)
	}
}
