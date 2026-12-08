package capability

import (
	"context"
	"testing"
	"time"
)

func TestMemoryStoreUsageAggregatesAndFilters(t *testing.T) {
	store := NewMemoryStore(90)
	ctx := context.Background()
	now := time.Now().UTC()

	calls := []Call{
		{TenantID: "t1", UserID: "u1", Capability: CapabilityLLM, Status: "success", LatencyMS: 100, PromptTokens: 10, CompletionTokens: 20, TotalTokens: 30, CreatedAt: now},
		{TenantID: "t1", UserID: "u1", Capability: CapabilityLLM, Status: "error", LatencyMS: 300, CreatedAt: now},
		{TenantID: "t1", UserID: "u2", Capability: CapabilitySearch, Status: "success", LatencyMS: 50, CreatedAt: now},
		{TenantID: "t2", UserID: "u1", Capability: CapabilityChat, Status: "success", LatencyMS: 10, CreatedAt: now},
		// Expired row must be ignored by both Usage and Calls.
		{TenantID: "t1", UserID: "u1", Capability: CapabilityLLM, Status: "success", LatencyMS: 999, CreatedAt: now.AddDate(0, 0, -120)},
	}
	for _, call := range calls {
		if err := store.Record(ctx, call); err != nil {
			t.Fatalf("record: %v", err)
		}
	}

	summary, err := store.Usage(ctx, Filter{TenantID: "t1", Days: 7})
	if err != nil {
		t.Fatalf("usage: %v", err)
	}
	if summary.Calls != 3 {
		t.Fatalf("calls = %d, want 3", summary.Calls)
	}
	if summary.Errors != 1 {
		t.Fatalf("errors = %d, want 1", summary.Errors)
	}
	if summary.TotalTokens != 30 {
		t.Fatalf("tokens = %d, want 30", summary.TotalTokens)
	}
	if len(summary.ByCapability) != 2 {
		t.Fatalf("by_capability = %+v", summary.ByCapability)
	}

	userSummary, err := store.Usage(ctx, Filter{TenantID: "t1", UserID: "u1", Days: 7})
	if err != nil {
		t.Fatalf("user usage: %v", err)
	}
	if userSummary.Calls != 2 {
		t.Fatalf("user calls = %d, want 2", userSummary.Calls)
	}

	list, err := store.Calls(ctx, Filter{TenantID: "t1", UserID: "u1", Days: 7})
	if err != nil {
		t.Fatalf("calls: %v", err)
	}
	if len(list) != 2 {
		t.Fatalf("listed = %d, want 2", len(list))
	}
}

func TestMemoryStorePrunesExpiredRows(t *testing.T) {
	store := NewMemoryStore(1)
	ctx := context.Background()
	if err := store.Record(ctx, Call{
		TenantID: "t1", UserID: "u1", Capability: CapabilitySearch,
		CreatedAt: time.Now().UTC().AddDate(0, 0, -5),
	}); err != nil {
		t.Fatalf("record: %v", err)
	}
	summary, err := store.Usage(ctx, Filter{TenantID: "t1", Days: 30})
	if err != nil {
		t.Fatalf("usage: %v", err)
	}
	if summary.Calls != 0 {
		t.Fatalf("pruned rows still counted: %d", summary.Calls)
	}
}

func TestMemoryStoreAggregatesBillableUnitsByCapability(t *testing.T) {
	store := NewMemoryStore(90)
	ctx := context.Background()
	now := time.Now().UTC()
	for _, call := range []Call{
		{TenantID: "t1", Capability: CapabilityASR, Status: "success", BillableUnits: 1500, BillingUnit: "audio_millisecond", CreatedAt: now},
		{TenantID: "t1", Capability: CapabilityASR, Status: "success", BillableUnits: 500, BillingUnit: "audio_millisecond", CreatedAt: now},
		{TenantID: "t1", Capability: CapabilityTTS, Status: "success", BillableUnits: 12, BillingUnit: "character", CreatedAt: now},
	} {
		if err := store.Record(ctx, call); err != nil {
			t.Fatalf("record: %v", err)
		}
	}
	summary, err := store.Usage(ctx, Filter{TenantID: "t1", Days: 7})
	if err != nil {
		t.Fatalf("usage: %v", err)
	}
	units := map[string]int64{}
	for _, row := range summary.ByCapability {
		units[row.Capability] = row.BillableUnits
	}
	if units[CapabilityASR] != 2000 || units[CapabilityTTS] != 12 {
		t.Fatalf("billable units = %+v", units)
	}
}

func TestPercentile(t *testing.T) {
	values := []int64{10, 20, 30, 40, 50}
	if got := percentile(values, 0.95); got != 50 {
		t.Fatalf("p95 = %d, want 50", got)
	}
	if got := percentile(nil, 0.95); got != 0 {
		t.Fatalf("empty p95 = %d, want 0", got)
	}
}
