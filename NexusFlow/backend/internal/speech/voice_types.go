package speech

import (
	"net/http"
	"strings"
	"time"
)

const (
	VoiceProfileActive   = "active"
	VoiceProfileArchived = "archived"

	VoiceAuthorizationDocumented = "documented"
	VoiceAuthorizationVerified   = "verified"
	VoiceAuthorizationRevoked    = "revoked"

	VoiceModelDraft     = "draft"
	VoiceModelReady     = "ready"
	VoiceModelPublished = "published"
	VoiceModelRetired   = "retired"

	VoiceModeZeroShot = "zero_shot"
	VoiceModeImported = "imported"
	VoiceModeTrained  = "trained"

	VoiceEngineVoxCPM2   = "voxcpm2"
	VoiceEngineCosyVoice = "cosyvoice"
	VoiceEngineRVC       = "rvc"
	VoiceEngineGPTSoVITS = "gpt_sovits"
	VoiceEngineKokoro    = "kokoro"

	VoicePermissionPreview   = "preview"
	VoicePermissionInference = "inference"
	VoicePermissionTrain     = "train"

	TrainingQueued    = "queued"
	TrainingRunning   = "running"
	TrainingSucceeded = "succeeded"
	TrainingFailed    = "failed"
	TrainingCancelled = "cancelled"

	CodeVoiceTrainingDuplicate = "VOICE_TRAINING_DUPLICATE_SUBMISSION"

	CodeVoiceNotFound                = "VOICE_NOT_FOUND"
	CodeVoiceModelNotFound           = "VOICE_MODEL_NOT_FOUND"
	CodeVoiceModelNotPublished       = "VOICE_MODEL_NOT_PUBLISHED"
	CodeVoiceAuthorizationMissing    = "VOICE_AUTHORIZATION_MISSING"
	CodeVoiceAuthorizationExpired    = "VOICE_AUTHORIZATION_EXPIRED"
	CodeVoiceAuthorizationRevoked    = "VOICE_AUTHORIZATION_REVOKED"
	CodeVoiceProductForbidden        = "VOICE_PRODUCT_FORBIDDEN"
	CodeVoiceScopeForbidden          = "VOICE_SCOPE_FORBIDDEN"
	CodeVoiceInvalidState            = "VOICE_INVALID_STATE"
	CodeVoiceInvalidReference        = "VOICE_INVALID_REFERENCE"
	CodeVoiceInvalidTrainingState    = "VOICE_INVALID_TRAINING_STATE"
	CodeVoiceArtifactNotFound        = "VOICE_ARTIFACT_NOT_FOUND"
	CodeVoiceInvalidRequestValue     = "VOICE_INVALID_REQUEST"
	CodeVoiceInvalidTrainingSampleID = "VOICE_INVALID_TRAINING_SAMPLE"
	CodeVoiceEngineUnavailable       = "VOICE_ENGINE_UNAVAILABLE"
	CodeVoiceEngineUnhealthy         = "VOICE_ENGINE_UNHEALTHY"
	CodeVoiceEngineRejected          = "VOICE_ENGINE_REJECTED"
)

var voiceEngines = map[string]struct{}{
	VoiceEngineVoxCPM2:   {},
	VoiceEngineCosyVoice: {},
	VoiceEngineRVC:       {},
	VoiceEngineGPTSoVITS: {},
	VoiceEngineKokoro:    {},
}

var voiceModes = map[string]struct{}{
	VoiceModeZeroShot: {},
	VoiceModeImported: {},
	VoiceModeTrained:  {},
}

var voiceGrantPermissions = map[string]struct{}{
	VoicePermissionPreview:   {},
	VoicePermissionInference: {},
	VoicePermissionTrain:     {},
}

// VoiceScope is carried by the caller on every inference request. Empty
// fields are wildcards at the grant layer but must match a non-empty profile
// scope, so a persona-scoped voice can never be borrowed by another persona.
type VoiceScope struct {
	AccountID string `json:"account_id,omitempty"`
	PersonaID string `json:"persona_id,omitempty"`
	ProjectID string `json:"project_id,omitempty"`
}

type VoiceAuthorization struct {
	Status          string     `json:"status"`
	Source          string     `json:"source"`
	EvidenceAssetID string     `json:"evidence_asset_id,omitempty"`
	ExpiresAt       *time.Time `json:"expires_at,omitempty"`
}

// VoiceProfile is the durable, tenant-owned identity of a voice. Reference
// audio is represented only by an asset ID; product callers never receive or
// persist an object-store path.
type VoiceProfile struct {
	ID                   string             `json:"voice_profile_id"`
	TenantID             string             `json:"tenant_id"`
	OwnerID              string             `json:"owner_id"`
	AccountID            string             `json:"account_id,omitempty"`
	PersonaID            string             `json:"persona_id,omitempty"`
	ProjectID            string             `json:"project_id,omitempty"`
	Name                 string             `json:"name"`
	Description          string             `json:"description,omitempty"`
	ReferenceAssetID     string             `json:"reference_asset_id"`
	ReferenceContentType string             `json:"reference_content_type"`
	ReferenceSHA256      string             `json:"reference_sha256"`
	ReferenceDurationMS  int64              `json:"reference_duration_ms,omitempty"`
	ReferenceSource      string             `json:"reference_source"`
	Authorization        VoiceAuthorization `json:"authorization"`
	State                string             `json:"state"`
	CreatedAt            time.Time          `json:"created_at"`
	UpdatedAt            time.Time          `json:"updated_at"`
}

type ProductGrant struct {
	ID          string     `json:"grant_id"`
	TenantID    string     `json:"tenant_id"`
	ProfileID   string     `json:"voice_profile_id"`
	ProductID   string     `json:"product_id"`
	Scope       VoiceScope `json:"scope"`
	Permissions []string   `json:"permissions"`
	ExpiresAt   *time.Time `json:"expires_at,omitempty"`
	CreatedBy   string     `json:"created_by"`
	CreatedAt   time.Time  `json:"created_at"`
}

// VoiceModelVersion pins the engine, artifact, training run, and quality
// observations used for one inference. Publishing retires the prior published
// version, while old output assets continue to reference their original ID.
type VoiceModelVersion struct {
	ID              string         `json:"voice_model_version_id"`
	TenantID        string         `json:"tenant_id"`
	ProfileID       string         `json:"voice_profile_id"`
	Version         int            `json:"version"`
	Engine          string         `json:"engine"`
	Mode            string         `json:"mode"`
	ArtifactAssetID string         `json:"artifact_asset_id,omitempty"`
	TrainingJobID   string         `json:"training_job_id,omitempty"`
	Status          string         `json:"status"`
	Quality         map[string]any `json:"quality,omitempty"`
	Metadata        map[string]any `json:"metadata,omitempty"`
	CreatedBy       string         `json:"created_by"`
	CreatedAt       time.Time      `json:"created_at"`
	PublishedAt     *time.Time     `json:"published_at,omitempty"`
	PublishedBy     string         `json:"published_by,omitempty"`
}

type TrainingJob struct {
	ID             string         `json:"training_job_id"`
	TenantID       string         `json:"tenant_id"`
	ProfileID      string         `json:"voice_profile_id"`
	Engine         string         `json:"engine"`
	Executor       string         `json:"executor"`
	IdempotencyKey string         `json:"idempotency_key,omitempty"`
	Status         string         `json:"status"`
	Progress       int            `json:"progress"`
	ErrorCode      string         `json:"error_code,omitempty"`
	Error          string         `json:"error,omitempty"`
	Config         map[string]any `json:"config,omitempty"`
	Metrics        map[string]any `json:"metrics,omitempty"`
	CreatedBy      string         `json:"created_by"`
	CreatedAt      time.Time      `json:"created_at"`
	UpdatedAt      time.Time      `json:"updated_at"`
	StartedAt      *time.Time     `json:"started_at,omitempty"`
	FinishedAt     *time.Time     `json:"finished_at,omitempty"`
}

// VoiceAuditEvent is append-only. Metadata deliberately stores an allowlisted
// set of facts at the handler boundary rather than arbitrary request bodies so
// consent evidence and training data are not copied into logs.
type VoiceAuditEvent struct {
	ID             string         `json:"audit_id"`
	TenantID       string         `json:"tenant_id"`
	ProfileID      string         `json:"voice_profile_id,omitempty"`
	ModelVersionID string         `json:"voice_model_version_id,omitempty"`
	ProductID      string         `json:"product_id,omitempty"`
	Action         string         `json:"action"`
	ActorID        string         `json:"actor_id"`
	TraceID        string         `json:"trace_id,omitempty"`
	Decision       string         `json:"decision"`
	ErrorCode      string         `json:"error_code,omitempty"`
	Metadata       map[string]any `json:"metadata,omitempty"`
	CreatedAt      time.Time      `json:"created_at"`
}

type VoiceSelection struct {
	Profile VoiceProfile
	Version VoiceModelVersion
	Grant   ProductGrant
}

func (a VoiceAuthorization) Valid(at time.Time) (string, string) {
	status := strings.ToLower(strings.TrimSpace(a.Status))
	switch status {
	case VoiceAuthorizationDocumented, VoiceAuthorizationVerified:
	case VoiceAuthorizationRevoked:
		return CodeVoiceAuthorizationRevoked, "voice authorization has been revoked"
	default:
		return CodeVoiceAuthorizationMissing, "voice authorization is not documented"
	}
	if strings.TrimSpace(a.Source) == "" {
		return CodeVoiceAuthorizationMissing, "voice authorization source is required"
	}
	if a.ExpiresAt != nil && !at.Before(a.ExpiresAt.UTC()) {
		return CodeVoiceAuthorizationExpired, "voice authorization has expired"
	}
	return "", ""
}

func VoiceProfileError(code, message string) *Error {
	status := http.StatusBadRequest
	switch code {
	case CodeVoiceNotFound, CodeVoiceModelNotFound, CodeVoiceArtifactNotFound:
		status = http.StatusNotFound
	case CodeVoiceProductForbidden, CodeVoiceScopeForbidden,
		CodeVoiceAuthorizationMissing, CodeVoiceAuthorizationExpired,
		CodeVoiceAuthorizationRevoked:
		status = http.StatusForbidden
	case CodeVoiceModelNotPublished, CodeVoiceInvalidState, CodeVoiceInvalidTrainingState,
		CodeVoiceTrainingDuplicate:
		status = http.StatusConflict
	case CodeVoiceEngineUnavailable, CodeVoiceEngineUnhealthy:
		status = http.StatusServiceUnavailable
	case CodeVoiceEngineRejected:
		status = http.StatusBadGateway
	}
	return APIError(code, message, false, status)
}

func normalizeVoiceList(values []string, allowed map[string]struct{}) []string {
	out := make([]string, 0, len(values))
	seen := map[string]struct{}{}
	for _, value := range values {
		value = strings.ToLower(strings.TrimSpace(value))
		if value == "" {
			continue
		}
		if allowed != nil {
			if _, ok := allowed[value]; !ok {
				continue
			}
		}
		if _, ok := seen[value]; ok {
			continue
		}
		seen[value] = struct{}{}
		out = append(out, value)
	}
	return out
}

func (g ProductGrant) Matches(tenantID, productID string, scope VoiceScope, permission string, at time.Time) bool {
	if g.TenantID != tenantID || g.ProductID != productID {
		return false
	}
	if g.ExpiresAt != nil && !at.Before(g.ExpiresAt.UTC()) {
		return false
	}
	if !scopeFieldMatches(g.Scope.AccountID, scope.AccountID) ||
		!scopeFieldMatches(g.Scope.PersonaID, scope.PersonaID) ||
		!scopeFieldMatches(g.Scope.ProjectID, scope.ProjectID) {
		return false
	}
	for _, item := range g.Permissions {
		if item == permission {
			return true
		}
	}
	return false
}

func scopeFieldMatches(grantValue, requestValue string) bool {
	grantValue = strings.TrimSpace(grantValue)
	requestValue = strings.TrimSpace(requestValue)
	return grantValue == "" || grantValue == requestValue
}

func profileScopeMatches(profile VoiceProfile, scope VoiceScope) bool {
	return profileScopeFieldMatches(profile.AccountID, scope.AccountID) &&
		profileScopeFieldMatches(profile.PersonaID, scope.PersonaID) &&
		profileScopeFieldMatches(profile.ProjectID, scope.ProjectID)
}

// profileScopeFieldMatches differs from scopeFieldMatches: a grant uses an
// empty field as a tenant-wide wildcard, while a non-empty profile scope is a
// hard constraint. An omitted request scope must never satisfy that constraint.
func profileScopeFieldMatches(profileValue, requestValue string) bool {
	profileValue = strings.TrimSpace(profileValue)
	requestValue = strings.TrimSpace(requestValue)
	return profileValue == "" || (requestValue != "" && profileValue == requestValue)
}
