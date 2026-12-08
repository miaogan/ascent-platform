// Package capability records platform-level calls (LLM, chat, search, ingest,
// sandbox, workflow) so model usage and per-user quality can be inspected from
// one place. Business events stay in the owning tenant service; this package
// only stores transport-level facts: who called what, how long it took, whether
// it failed and how many tokens it consumed.
package capability

import (
	"context"
	"math"
	"sort"
	"strings"
	"sync"
	"time"
)

// Capability names a platform primitive. Keep the set closed so dashboards and
// quotas can switch on it safely.
const (
	CapabilityLLM      = "llm"
	CapabilityChat     = "chat"
	CapabilitySearch   = "search"
	CapabilityIngest   = "ingest"
	CapabilitySandbox  = "sandbox"
	CapabilityWorkflow = "workflow"
	CapabilityASR      = "asr"
	CapabilityTTS      = "tts"
)

// Usage sources describe where token counts came from.
const (
	UsageSourceResponse = "response"
	UsageSourceStream   = "stream"
	UsageSourceMissing  = "missing"
)

// Call is one recorded invocation.
type Call struct {
	ID               string    `json:"id,omitempty"`
	TenantID         string    `json:"tenant_id"`
	UserID           string    `json:"user_id"`
	Capability       string    `json:"capability"`
	Model            string    `json:"model,omitempty"`
	Route            string    `json:"route,omitempty"`
	Status           string    `json:"status"`
	HTTPStatus       int       `json:"http_status"`
	ErrorCode        string    `json:"error_code,omitempty"`
	LatencyMS        int64     `json:"latency_ms"`
	FirstTokenMS     int64     `json:"first_token_ms,omitempty"`
	PromptTokens     int       `json:"prompt_tokens"`
	CompletionTokens int       `json:"completion_tokens"`
	TotalTokens      int       `json:"total_tokens"`
	BillableUnits    int64     `json:"billable_units,omitempty"`
	BillingUnit      string    `json:"billing_unit,omitempty"`
	UsageSource      string    `json:"usage_source"`
	TraceID          string    `json:"trace_id,omitempty"`
	CreatedAt        time.Time `json:"created_at"`
}

// Filter narrows call listings and aggregates.
type Filter struct {
	TenantID   string
	UserID     string
	Capability string
	Days       int
	Limit      int
}

// CapabilityUsage is one row of the per-capability breakdown.
type CapabilityUsage struct {
	Capability       string  `json:"capability"`
	Calls            int64   `json:"calls"`
	Errors           int64   `json:"errors"`
	PromptTokens     int64   `json:"prompt_tokens"`
	CompletionTokens int64   `json:"completion_tokens"`
	TotalTokens      int64   `json:"total_tokens"`
	BillableUnits    int64   `json:"billable_units"`
	AvgLatencyMS     float64 `json:"avg_latency_ms"`
}

// UsageSummary aggregates calls for a tenant/user window.
type UsageSummary struct {
	Days             int               `json:"days"`
	Calls            int64             `json:"calls"`
	Errors           int64             `json:"errors"`
	PromptTokens     int64             `json:"prompt_tokens"`
	CompletionTokens int64             `json:"completion_tokens"`
	TotalTokens      int64             `json:"total_tokens"`
	AvgLatencyMS     float64           `json:"avg_latency_ms"`
	P95LatencyMS     int64             `json:"p95_latency_ms"`
	ByCapability     []CapabilityUsage `json:"by_capability"`
}

// Store is the persistence boundary shared by every gateway replica.
type Store interface {
	Record(ctx context.Context, call Call) error
	Calls(ctx context.Context, filter Filter) ([]Call, error)
	Usage(ctx context.Context, filter Filter) (UsageSummary, error)
	Close() error
}

// DefaultDays is the window used when a caller omits ?days.
const DefaultDays = 7

// MaxDays bounds the reporting window.
const MaxDays = 90

// NewStore selects the backend: memory (default) or postgres.
func NewStore(driver, dsn string, retentionDays int) (Store, error) {
	if strings.EqualFold(strings.TrimSpace(driver), "postgres") {
		return NewPostgresStore(dsn, retentionDays)
	}
	return NewMemoryStore(retentionDays), nil
}

func normalizeFilter(f Filter) Filter {
	if f.Days <= 0 {
		f.Days = DefaultDays
	}
	if f.Days > MaxDays {
		f.Days = MaxDays
	}
	if f.Limit <= 0 {
		f.Limit = 50
	}
	if f.Limit > 500 {
		f.Limit = 500
	}
	return f
}

func since(f Filter) time.Time {
	return time.Now().UTC().AddDate(0, 0, -f.Days)
}

func statusOf(call Call) string {
	if call.Status != "" {
		return call.Status
	}
	if call.HTTPStatus >= 400 {
		return "error"
	}
	return "success"
}

// MemoryStore keeps calls in process memory; suitable for dev-all and tests.
type MemoryStore struct {
	mu        sync.RWMutex
	calls     []Call
	retention time.Duration
}

func NewMemoryStore(retentionDays int) *MemoryStore {
	return &MemoryStore{retention: retentionWindow(retentionDays)}
}

func (m *MemoryStore) Record(_ context.Context, call Call) error {
	if call.CreatedAt.IsZero() {
		call.CreatedAt = time.Now().UTC()
	}
	call.Status = statusOf(call)
	if call.UsageSource == "" {
		call.UsageSource = UsageSourceMissing
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.calls = append(m.calls, call)
	m.pruneLocked()
	return nil
}

func (m *MemoryStore) Calls(_ context.Context, filter Filter) ([]Call, error) {
	filter = normalizeFilter(filter)
	cutoff := since(filter)
	m.mu.RLock()
	defer m.mu.RUnlock()
	out := make([]Call, 0, filter.Limit)
	for i := len(m.calls) - 1; i >= 0 && len(out) < filter.Limit; i-- {
		if matches(m.calls[i], filter, cutoff) {
			out = append(out, m.calls[i])
		}
	}
	return out, nil
}

func (m *MemoryStore) Usage(_ context.Context, filter Filter) (UsageSummary, error) {
	filter = normalizeFilter(filter)
	cutoff := since(filter)
	m.mu.RLock()
	defer m.mu.RUnlock()

	summary := UsageSummary{Days: filter.Days, ByCapability: []CapabilityUsage{}}
	var latencies []int64
	byCap := map[string]*CapabilityUsage{}
	for _, call := range m.calls {
		if !matches(call, filter, cutoff) {
			continue
		}
		summary.Calls++
		if call.Status == "error" {
			summary.Errors++
		}
		summary.PromptTokens += int64(call.PromptTokens)
		summary.CompletionTokens += int64(call.CompletionTokens)
		summary.TotalTokens += int64(call.TotalTokens)
		latencies = append(latencies, call.LatencyMS)

		row := byCap[call.Capability]
		if row == nil {
			row = &CapabilityUsage{Capability: call.Capability}
			byCap[call.Capability] = row
		}
		row.Calls++
		if call.Status == "error" {
			row.Errors++
		}
		row.PromptTokens += int64(call.PromptTokens)
		row.CompletionTokens += int64(call.CompletionTokens)
		row.TotalTokens += int64(call.TotalTokens)
		row.BillableUnits += call.BillableUnits
		row.AvgLatencyMS = avg(row.AvgLatencyMS, row.Calls, call.LatencyMS)
	}
	if summary.Calls > 0 {
		summary.AvgLatencyMS = float64(sum(latencies)) / float64(len(latencies))
		summary.P95LatencyMS = percentile(latencies, 0.95)
	}
	for _, row := range byCap {
		summary.ByCapability = append(summary.ByCapability, *row)
	}
	sort.Slice(summary.ByCapability, func(i, j int) bool {
		return summary.ByCapability[i].Capability < summary.ByCapability[j].Capability
	})
	return summary, nil
}

func (m *MemoryStore) Close() error { return nil }

func (m *MemoryStore) pruneLocked() {
	if m.retention <= 0 {
		return
	}
	cutoff := time.Now().UTC().Add(-m.retention)
	kept := m.calls[:0]
	for _, call := range m.calls {
		if call.CreatedAt.After(cutoff) {
			kept = append(kept, call)
		}
	}
	m.calls = kept
}

func matches(call Call, filter Filter, cutoff time.Time) bool {
	if call.CreatedAt.Before(cutoff) {
		return false
	}
	if filter.TenantID != "" && call.TenantID != filter.TenantID {
		return false
	}
	if filter.UserID != "" && call.UserID != filter.UserID {
		return false
	}
	if filter.Capability != "" && call.Capability != filter.Capability {
		return false
	}
	return true
}

func retentionWindow(days int) time.Duration {
	if days <= 0 {
		days = 90
	}
	return time.Duration(days) * 24 * time.Hour
}

func avg(current float64, count int64, value int64) float64 {
	if count <= 0 {
		return 0
	}
	return (current*float64(count-1) + float64(value)) / float64(count)
}

func sum(values []int64) int64 {
	var total int64
	for _, v := range values {
		total += v
	}
	return total
}

// percentile returns the nearest-rank percentile of a latency slice.
func percentile(values []int64, p float64) int64 {
	if len(values) == 0 {
		return 0
	}
	sorted := append([]int64(nil), values...)
	sort.Slice(sorted, func(i, j int) bool { return sorted[i] < sorted[j] })
	// Nearest-rank: the smallest value whose rank covers p of the sample.
	index := int(math.Ceil(p*float64(len(sorted)))) - 1
	if index < 0 {
		index = 0
	}
	if index >= len(sorted) {
		index = len(sorted) - 1
	}
	return sorted[index]
}
