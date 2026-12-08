// Package speech implements the offline (non-streaming) ASR/TTS boundary.
// Speech inference runs behind a dedicated service so DAG execution never
// blocks on or owns GPU resources directly.
package speech

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"
)

const (
	CapabilityASR = "asr"
	CapabilityTTS = "tts"

	CodeCapabilityUnavailable = "CAPABILITY_UNAVAILABLE"
	CodeCapacityExceeded      = "SPEECH_CAPACITY_EXCEEDED"
	CodeQuotaExceeded         = "SPEECH_QUOTA_EXCEEDED"
	CodeAssetNotFound         = "ASSET_NOT_FOUND"
	CodeInvalidRequest        = "INVALID_SPEECH_REQUEST"

	BillingUnitAudioMillisecond = "audio_millisecond"
	BillingUnitCharacter        = "character"

	PriorityNormal = "normal"
	PriorityHigh   = "high"
)

// Error is the stable cross-service error envelope. Gateway and workflow
// clients preserve the code rather than reducing failures to a generic 502.
type Error struct {
	Code      string `json:"code"`
	Message   string `json:"message"`
	Retryable bool   `json:"retryable"`
	TraceID   string `json:"trace_id,omitempty"`
	HTTP      int    `json:"-"`
}

func (e *Error) Error() string {
	if e == nil {
		return ""
	}
	return e.Code + ": " + e.Message
}

func APIError(code, message string, retryable bool, status int) *Error {
	return &Error{Code: code, Message: message, Retryable: retryable, HTTP: status}
}

func Unavailable(message string) *Error {
	return APIError(CodeCapabilityUnavailable, message, true, http.StatusServiceUnavailable)
}

func Invalid(message string) *Error {
	return APIError(CodeInvalidRequest, message, false, http.StatusBadRequest)
}

func errorEnvelope(err error) (int, []byte) {
	var se *Error
	if !errors.As(err, &se) {
		se = Unavailable("speech capability is unavailable")
	}
	if se.HTTP <= 0 {
		se.HTTP = http.StatusServiceUnavailable
	}
	body, _ := json.Marshal(map[string]any{"error": se})
	return se.HTTP, body
}

// Meta travels from the gateway or workflow engine into the speech service.
type Meta struct {
	TenantID  string
	UserID    string
	TraceID   string
	RequestID string
}

type ASRRequest struct {
	AssetID  string `json:"asset_id"`
	Language string `json:"language,omitempty"`
	Prompt   string `json:"prompt,omitempty"`
	Priority string `json:"priority,omitempty"`
}

type ASRResponse struct {
	Text          string  `json:"text"`
	Language      string  `json:"language,omitempty"`
	AssetID       string  `json:"asset_id"`
	Model         string  `json:"model"`
	Provider      string  `json:"provider"`
	Device        string  `json:"device,omitempty"`
	DurationMS    int64   `json:"duration_ms"`
	ProviderMS    int64   `json:"provider_ms,omitempty"`
	AudioSeconds  float64 `json:"audio_seconds"`
	BillableUnits int64   `json:"billable_units"`
	BillingUnit   string  `json:"billing_unit"`
	TraceID       string  `json:"trace_id"`
}

type TTSRequest struct {
	Text                string  `json:"text"`
	Voice               string  `json:"voice,omitempty"`
	VoiceProfileID      string  `json:"voice_profile_id,omitempty"`
	VoiceModelID        string  `json:"voice_model_id,omitempty"`
	VoiceModelVersionID string  `json:"voice_model_version_id,omitempty"`
	ProductID           string  `json:"product_id,omitempty"`
	AccountID           string  `json:"account_id,omitempty"`
	PersonaID           string  `json:"persona_id,omitempty"`
	ProjectID           string  `json:"project_id,omitempty"`
	Operation           string  `json:"operation,omitempty"`
	Format              string  `json:"format,omitempty"`
	Speed               float64 `json:"speed,omitempty"`
	Priority            string  `json:"priority,omitempty"`
}

type TTSResponse struct {
	AssetID             string `json:"asset_id"`
	ContentType         string `json:"content_type"`
	SizeBytes           int64  `json:"size_bytes"`
	Model               string `json:"model"`
	Voice               string `json:"voice"`
	VoiceProfileID      string `json:"voice_profile_id,omitempty"`
	VoiceModelVersionID string `json:"voice_model_version_id,omitempty"`
	VoiceModelVersion   int    `json:"voice_model_version,omitempty"`
	Provider            string `json:"provider"`
	Device              string `json:"device,omitempty"`
	LatencyMS           int64  `json:"latency_ms"`
	BillableUnits       int64  `json:"billable_units"`
	BillingUnit         string `json:"billing_unit"`
	TraceID             string `json:"trace_id"`
}

type TranscribeInput struct {
	Data        []byte
	FileName    string
	ContentType string
	Language    string
	Prompt      string
	Meta        Meta
}

type Transcription struct {
	Text         string
	Language     string
	AudioSeconds float64
	Device       string
	ProcessingMS int64
}

type SynthesisInput struct {
	Text                string
	Voice               string
	Format              string
	Speed               float64
	Meta                Meta
	VoiceProfileID      string
	VoiceModelVersionID string
	VoiceModelVersion   int
	VoiceEngine         string
	ReferenceAssetID    string
	ReferenceText       string
	ArtifactAssetID     string
	ProductID           string
	Operation           string
	Scope               VoiceScope
}

type Synthesis struct {
	Data        []byte
	ContentType string
	Device      string
}

// Provider is the only boundary that owns model access.
type Provider interface {
	Name() string
	ASRModel() string
	TTSModel() string
	ASRReady() bool
	TTSReady() bool
	Transcribe(ctx context.Context, in TranscribeInput) (Transcription, error)
	Synthesize(ctx context.Context, in SynthesisInput) (Synthesis, error)
}

func NormalizePriority(raw string) (string, error) {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "", PriorityNormal:
		return PriorityNormal, nil
	case PriorityHigh:
		return PriorityHigh, nil
	default:
		return "", fmt.Errorf("priority must be normal or high")
	}
}
