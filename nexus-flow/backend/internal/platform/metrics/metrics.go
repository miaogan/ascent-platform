package metrics

import (
	"net/http"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
	"github.com/prometheus/client_golang/prometheus/promhttp"
)

// QueueLength backs the K8s HPA custom metric described in the design doc.
var QueueLength = promauto.NewGaugeVec(prometheus.GaugeOpts{
	Name: "nexusflow_queue_length",
	Help: "Number of pending messages per topic.",
}, []string{"service", "topic"})

// ProcessingLatency tracks per-stage processing latency.
var ProcessingLatency = promauto.NewHistogramVec(prometheus.HistogramOpts{
	Name:    "nexusflow_processing_latency_seconds",
	Help:    "Processing latency by stage.",
	Buckets: prometheus.DefBuckets,
}, []string{"service", "stage"})

// GuardrailScans counts guardrail evaluations by direction and decision.
var GuardrailScans = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "nexusflow_guardrail_scans_total",
	Help: "Guardrail evaluations by direction and decision.",
}, []string{"direction", "result"})

// GuardrailBlocks counts enforced blocks by direction and category.
var GuardrailBlocks = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "nexusflow_guardrail_blocks_total",
	Help: "Guardrail blocks by direction and category.",
}, []string{"direction", "category"})

// GuardrailScanLatency tracks local rule evaluation latency.
var GuardrailScanLatency = promauto.NewHistogramVec(prometheus.HistogramOpts{
	Name:    "nexusflow_guardrail_scan_duration_seconds",
	Help:    "Guardrail scan latency by direction.",
	Buckets: []float64{0.001, 0.002, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5},
}, []string{"direction"})

// HTTPRequests counts gateway requests by route pattern, method and status.
// Route uses the registered pattern (e.g. /v1/files/:id), not the raw path, so
// path parameters never explode label cardinality.
var HTTPRequests = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "nexusflow_http_requests_total",
	Help: "Gateway HTTP requests by route, method and status.",
}, []string{"route", "method", "status"})

// HTTPRequestDuration tracks end-to-end gateway latency per route/method.
var HTTPRequestDuration = promauto.NewHistogramVec(prometheus.HistogramOpts{
	Name:    "nexusflow_http_request_duration_seconds",
	Help:    "Gateway HTTP request duration by route and method.",
	Buckets: prometheus.DefBuckets,
}, []string{"route", "method"})

// CapabilityCalls counts platform capability calls. user_id is deliberately not
// a label; per-user detail lives in capability_calls (PostgreSQL).
var CapabilityCalls = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "nexusflow_capability_calls_total",
	Help: "Platform capability calls by capability, route and status.",
}, []string{"capability", "route", "status"})

// CapabilityLatency tracks capability call latency in seconds.
var CapabilityLatency = promauto.NewHistogramVec(prometheus.HistogramOpts{
	Name:    "nexusflow_capability_latency_seconds",
	Help:    "Platform capability call latency by capability.",
	Buckets: prometheus.DefBuckets,
}, []string{"capability"})

// Speech queue metrics expose the isolated model-worker saturation boundary.
var SpeechRequests = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "nexusflow_speech_requests_total",
	Help: "Offline speech requests by operation, status and error code.",
}, []string{"operation", "status", "error_code"})

var SpeechQueueWait = promauto.NewHistogramVec(prometheus.HistogramOpts{
	Name:    "nexusflow_speech_queue_wait_seconds",
	Help:    "Time an offline speech request waited for model-worker capacity.",
	Buckets: []float64{0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 2, 5, 10, 30, 60},
}, []string{"operation"})

var SpeechActive = promauto.NewGauge(prometheus.GaugeOpts{
	Name: "nexusflow_speech_active_requests",
	Help: "Offline speech requests currently using model-worker capacity.",
})

var SpeechPending = promauto.NewGauge(prometheus.GaugeOpts{
	Name: "nexusflow_speech_pending_requests",
	Help: "Offline speech requests waiting for model-worker capacity.",
})

func Handler() http.Handler {
	return promhttp.Handler()
}
