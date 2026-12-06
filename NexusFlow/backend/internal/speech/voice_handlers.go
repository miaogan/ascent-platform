package speech

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/nexusflow/nexusflow/backend/internal/asset"
)

type CreateVoiceProfileRequest struct {
	Name             string             `json:"name"`
	Description      string             `json:"description,omitempty"`
	AccountID        string             `json:"account_id,omitempty"`
	PersonaID        string             `json:"persona_id,omitempty"`
	ProjectID        string             `json:"project_id,omitempty"`
	ReferenceAssetID string             `json:"reference_asset_id"`
	ReferenceSource  string             `json:"reference_source"`
	Authorization    VoiceAuthorization `json:"authorization"`
}

type CreateVoiceGrantRequest struct {
	ProductID   string     `json:"product_id"`
	AccountID   string     `json:"account_id,omitempty"`
	PersonaID   string     `json:"persona_id,omitempty"`
	ProjectID   string     `json:"project_id,omitempty"`
	Permissions []string   `json:"permissions,omitempty"`
	ExpiresAt   *time.Time `json:"expires_at,omitempty"`
}

type CreateVoiceModelRequest struct {
	Engine          string         `json:"engine"`
	Mode            string         `json:"mode"`
	ArtifactAssetID string         `json:"artifact_asset_id,omitempty"`
	TrainingJobID   string         `json:"training_job_id,omitempty"`
	Status          string         `json:"status,omitempty"`
	Quality         map[string]any `json:"quality,omitempty"`
	Metadata        map[string]any `json:"metadata,omitempty"`
}

type CreateVoiceTrainingJobRequest struct {
	Engine         string         `json:"engine"`
	Executor       string         `json:"executor"`
	IdempotencyKey string         `json:"idempotency_key,omitempty"`
	Config         map[string]any `json:"config,omitempty"`
}

type UpdateVoiceTrainingJobRequest struct {
	Status    string         `json:"status"`
	Progress  int            `json:"progress,omitempty"`
	ErrorCode string         `json:"error_code,omitempty"`
	Error     string         `json:"error,omitempty"`
	Metrics   map[string]any `json:"metrics,omitempty"`
}

func (s *Service) createVoiceProfile(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	var request CreateVoiceProfileRequest
	if err := decodeJSON(w, r, &request); err != nil {
		writeSpeechError(w, Invalid("invalid JSON request"), meta.TraceID)
		return
	}
	request.Name = strings.TrimSpace(request.Name)
	request.ReferenceAssetID = strings.TrimSpace(request.ReferenceAssetID)
	request.ReferenceSource = strings.TrimSpace(request.ReferenceSource)
	request.Authorization.Status = strings.ToLower(strings.TrimSpace(request.Authorization.Status))
	request.Authorization.Source = strings.TrimSpace(request.Authorization.Source)
	if request.Name == "" || request.ReferenceAssetID == "" {
		writeSpeechError(w, Invalid("name and reference_asset_id are required"), meta.TraceID)
		return
	}
	if request.ReferenceSource == "" {
		request.ReferenceSource = request.Authorization.Source
	}
	if request.ReferenceSource == "" {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidReference, "reference_source is required",
		), meta.TraceID)
		return
	}
	if code, message := request.Authorization.Valid(timeNowUTC()); code != "" {
		writeSpeechError(w, VoiceProfileError(code, message), meta.TraceID)
		return
	}
	reference, err := s.assets.Get(r.Context(), meta.TenantID, request.ReferenceAssetID)
	if err != nil {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidReference, "reference asset is not available in this tenant",
		), meta.TraceID)
		return
	}
	if reference.Kind != asset.KindAudioInput {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidReference, "reference asset must be an uploaded audio input",
		), meta.TraceID)
		return
	}
	if asset.FormatForContentType(reference.ContentType) == "" {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidReference, "reference asset is not a supported audio format",
		), meta.TraceID)
		return
	}
	_, reader, err := asset.Open(
		r.Context(), s.assets, s.objects, meta.TenantID, reference.ID,
	)
	if err != nil {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidReference, "reference audio could not be read",
		), meta.TraceID)
		return
	}
	referenceBytes, readErr := readVoiceReference(reader)
	_ = reader.Close()
	if readErr != nil {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidReference, "reference audio could not be read",
		), meta.TraceID)
		return
	}
	referenceDurationMS, validationErr := inspectVoiceReference(
		referenceBytes, reference.ContentType,
	)
	if validationErr != nil {
		writeSpeechError(w, validationErr, meta.TraceID)
		return
	}
	request.Authorization.EvidenceAssetID = strings.TrimSpace(request.Authorization.EvidenceAssetID)
	if request.Authorization.EvidenceAssetID != "" {
		if _, err := s.assets.Get(
			r.Context(), meta.TenantID, request.Authorization.EvidenceAssetID,
		); err != nil {
			writeSpeechError(w, VoiceProfileError(
				CodeVoiceAuthorizationMissing,
				"authorization evidence asset is not available in this tenant",
			), meta.TraceID)
			return
		}
	}
	now := timeNowUTC()
	profile := VoiceProfile{
		ID:                   uuid.NewString(),
		TenantID:             meta.TenantID,
		OwnerID:              meta.UserID,
		AccountID:            strings.TrimSpace(request.AccountID),
		PersonaID:            strings.TrimSpace(request.PersonaID),
		ProjectID:            strings.TrimSpace(request.ProjectID),
		Name:                 request.Name,
		Description:          strings.TrimSpace(request.Description),
		ReferenceAssetID:     reference.ID,
		ReferenceContentType: reference.ContentType,
		ReferenceSHA256:      reference.SHA256,
		ReferenceDurationMS:  referenceDurationMS,
		ReferenceSource:      request.ReferenceSource,
		Authorization:        request.Authorization,
		State:                VoiceProfileActive,
		CreatedAt:            now,
		UpdatedAt:            now,
	}
	saved, err := s.voices.CreateProfile(r.Context(), profile)
	if err != nil {
		writeSpeechError(w, Unavailable("voice profile could not be stored"), meta.TraceID)
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: saved.ID,
		Action:    "voice.profile.create",
		Decision:  "allow",
		Metadata: map[string]any{
			"reference_asset_id": saved.ReferenceAssetID,
			"authorization":      saved.Authorization.Status,
		},
	})
	writeJSON(w, http.StatusCreated, map[string]any{"profile": saved})
}

func (s *Service) listVoiceProfiles(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profiles, err := s.voices.ListProfiles(r.Context(), meta.TenantID)
	if err != nil {
		writeSpeechError(w, Unavailable("voice profiles could not be listed"), meta.TraceID)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"profiles": profiles})
}

func (s *Service) getVoiceProfile(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profile, err := s.voices.GetProfile(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	grants, err := s.voices.ListGrants(r.Context(), meta.TenantID, profile.ID)
	if err != nil {
		writeSpeechError(w, Unavailable("voice grants could not be listed"), meta.TraceID)
		return
	}
	versions, err := s.voices.ListVersions(r.Context(), meta.TenantID, profile.ID)
	if err != nil {
		writeSpeechError(w, Unavailable("voice model versions could not be listed"), meta.TraceID)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"profile": profile, "grants": grants, "versions": versions,
	})
}

func (s *Service) updateVoiceAuthorization(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profile, err := s.voices.GetProfile(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	var authorization VoiceAuthorization
	if err := decodeJSON(w, r, &authorization); err != nil {
		writeSpeechError(w, Invalid("invalid JSON request"), meta.TraceID)
		return
	}
	authorization.Status = strings.ToLower(strings.TrimSpace(authorization.Status))
	authorization.Source = strings.TrimSpace(authorization.Source)
	authorization.EvidenceAssetID = strings.TrimSpace(authorization.EvidenceAssetID)
	switch authorization.Status {
	case VoiceAuthorizationDocumented, VoiceAuthorizationVerified:
		if authorization.Source == "" {
			writeSpeechError(w, VoiceProfileError(
				CodeVoiceAuthorizationMissing, "authorization source is required",
			), meta.TraceID)
			return
		}
	case VoiceAuthorizationRevoked:
	default:
		writeSpeechError(w, Invalid(
			"authorization status must be documented, verified or revoked",
		), meta.TraceID)
		return
	}
	if authorization.EvidenceAssetID != "" {
		if _, err := s.assets.Get(
			r.Context(), meta.TenantID, authorization.EvidenceAssetID,
		); err != nil {
			writeSpeechError(w, VoiceProfileError(
				CodeVoiceAuthorizationMissing,
				"authorization evidence asset is not available in this tenant",
			), meta.TraceID)
			return
		}
	}
	updated, err := s.voices.UpdateAuthorization(
		r.Context(), meta.TenantID, profile.ID, authorization, timeNowUTC(),
	)
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: profile.ID,
		Action:    "voice.authorization.update",
		Decision:  "allow",
		Metadata:  map[string]any{"authorization": updated.Authorization.Status},
	})
	writeJSON(w, http.StatusOK, map[string]any{"profile": updated})
}

func (s *Service) createVoiceGrant(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profile, err := s.voices.GetProfile(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	var request CreateVoiceGrantRequest
	if err := decodeJSON(w, r, &request); err != nil {
		writeSpeechError(w, Invalid("invalid JSON request"), meta.TraceID)
		return
	}
	request.ProductID = strings.TrimSpace(request.ProductID)
	if request.ProductID == "" {
		writeSpeechError(w, Invalid("product_id is required"), meta.TraceID)
		return
	}
	permissions := normalizeVoiceList(request.Permissions, voiceGrantPermissions)
	if len(permissions) == 0 {
		permissions = []string{VoicePermissionPreview, VoicePermissionInference}
	}
	if len(request.Permissions) > 0 {
		for _, permission := range request.Permissions {
			permission = strings.ToLower(strings.TrimSpace(permission))
			if _, ok := voiceGrantPermissions[permission]; !ok {
				writeSpeechError(w, Invalid("permissions contain an unsupported value"), meta.TraceID)
				return
			}
		}
	}
	now := timeNowUTC()
	if request.ExpiresAt != nil && !now.Before(request.ExpiresAt.UTC()) {
		writeSpeechError(w, Invalid("grant expires_at must be in the future"), meta.TraceID)
		return
	}
	grant := ProductGrant{
		ID:        uuid.NewString(),
		TenantID:  meta.TenantID,
		ProfileID: profile.ID,
		ProductID: request.ProductID,
		Scope: VoiceScope{
			AccountID: strings.TrimSpace(request.AccountID),
			PersonaID: strings.TrimSpace(request.PersonaID),
			ProjectID: strings.TrimSpace(request.ProjectID),
		},
		Permissions: permissions,
		ExpiresAt:   request.ExpiresAt,
		CreatedBy:   meta.UserID,
		CreatedAt:   now,
	}
	saved, err := s.voices.CreateGrant(r.Context(), grant)
	if err != nil {
		writeSpeechError(w, Unavailable("voice grant could not be stored"), meta.TraceID)
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: profile.ID,
		ProductID: saved.ProductID,
		Action:    "voice.grant.create",
		Decision:  "allow",
		Metadata: map[string]any{
			"grant_id":    saved.ID,
			"permissions": saved.Permissions,
		},
	})
	writeJSON(w, http.StatusCreated, map[string]any{"grant": saved})
}

func (s *Service) createVoiceModelVersion(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profile, err := s.voices.GetProfile(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	var request CreateVoiceModelRequest
	if err := decodeJSON(w, r, &request); err != nil {
		writeSpeechError(w, Invalid("invalid JSON request"), meta.TraceID)
		return
	}
	request.Engine = strings.ToLower(strings.TrimSpace(request.Engine))
	request.Mode = strings.ToLower(strings.TrimSpace(request.Mode))
	request.Status = strings.ToLower(strings.TrimSpace(request.Status))
	request.ArtifactAssetID = strings.TrimSpace(request.ArtifactAssetID)
	request.TrainingJobID = strings.TrimSpace(request.TrainingJobID)
	if _, ok := voiceEngines[request.Engine]; !ok {
		writeSpeechError(w, Invalid("engine is not supported"), meta.TraceID)
		return
	}
	if _, ok := voiceModes[request.Mode]; !ok {
		writeSpeechError(w, Invalid("mode must be zero_shot, imported or trained"), meta.TraceID)
		return
	}
	if request.Status == "" {
		request.Status = VoiceModelReady
	}
	if request.Status != VoiceModelDraft && request.Status != VoiceModelReady {
		writeSpeechError(w, Invalid("status must be draft or ready"), meta.TraceID)
		return
	}
	if request.Mode != VoiceModeZeroShot && request.ArtifactAssetID == "" {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceArtifactNotFound, "artifact_asset_id is required for imported or trained models",
		), meta.TraceID)
		return
	}
	if request.ArtifactAssetID != "" {
		if _, err := s.assets.Get(r.Context(), meta.TenantID, request.ArtifactAssetID); err != nil {
			writeSpeechError(w, VoiceProfileError(
				CodeVoiceArtifactNotFound, "model artifact is not available in this tenant",
			), meta.TraceID)
			return
		}
	}
	if request.TrainingJobID != "" {
		job, err := s.voices.GetTrainingJob(r.Context(), meta.TenantID, request.TrainingJobID)
		if err != nil || job.ProfileID != profile.ID || job.Engine != request.Engine {
			writeSpeechError(w, VoiceProfileError(
				CodeVoiceInvalidTrainingState, "training job does not match this voice profile and engine",
			), meta.TraceID)
			return
		}
		if job.Status != TrainingSucceeded {
			writeSpeechError(w, VoiceProfileError(
				CodeVoiceInvalidTrainingState, "training job has not succeeded",
			), meta.TraceID)
			return
		}
	}
	now := timeNowUTC()
	version := VoiceModelVersion{
		ID:              uuid.NewString(),
		TenantID:        meta.TenantID,
		ProfileID:       profile.ID,
		Engine:          request.Engine,
		Mode:            request.Mode,
		ArtifactAssetID: request.ArtifactAssetID,
		TrainingJobID:   request.TrainingJobID,
		Status:          request.Status,
		Quality:         cloneMap(request.Quality),
		Metadata:        cloneMap(request.Metadata),
		CreatedBy:       meta.UserID,
		CreatedAt:       now,
	}
	saved, err := s.voices.CreateVersion(r.Context(), version)
	if err != nil {
		writeSpeechError(w, Unavailable("voice model version could not be stored"), meta.TraceID)
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID:      profile.ID,
		ModelVersionID: saved.ID,
		Action:         "voice.version.create",
		Decision:       "allow",
		Metadata: map[string]any{
			"engine": saved.Engine,
			"mode":   saved.Mode,
			"status": saved.Status,
		},
	})
	writeJSON(w, http.StatusCreated, map[string]any{"version": saved})
}

func (s *Service) listVoiceModelVersions(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profileID := r.PathValue("id")
	if _, err := s.voices.GetProfile(r.Context(), meta.TenantID, profileID); err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	versions, err := s.voices.ListVersions(r.Context(), meta.TenantID, profileID)
	if err != nil {
		writeSpeechError(w, Unavailable("voice model versions could not be listed"), meta.TraceID)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"versions": versions})
}

func (s *Service) publishVoiceModelVersion(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profileID := r.PathValue("id")
	profile, err := s.voices.GetProfile(r.Context(), meta.TenantID, profileID)
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	if profile.State != VoiceProfileActive {
		writeSpeechError(w, VoiceProfileError(CodeVoiceInvalidState, "voice profile is not active"), meta.TraceID)
		return
	}
	if code, message := profile.Authorization.Valid(timeNowUTC()); code != "" {
		writeSpeechError(w, VoiceProfileError(code, message), meta.TraceID)
		return
	}
	version, err := s.voices.PublishVersion(
		r.Context(), meta.TenantID, profileID, r.PathValue("versionID"), meta.UserID,
	)
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceModelNotFound, "voice model version not found")
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID:      profileID,
		ModelVersionID: version.ID,
		Action:         "voice.version.publish",
		Decision:       "allow",
		Metadata:       map[string]any{"version": version.Version, "engine": version.Engine},
	})
	writeJSON(w, http.StatusOK, map[string]any{"version": version})
}

func (s *Service) createVoiceTrainingJob(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profile, err := s.voices.GetProfile(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	var request CreateVoiceTrainingJobRequest
	if err := decodeJSON(w, r, &request); err != nil {
		writeSpeechError(w, Invalid("invalid JSON request"), meta.TraceID)
		return
	}
	request.Engine = strings.ToLower(strings.TrimSpace(request.Engine))
	request.Executor = strings.ToLower(strings.TrimSpace(request.Executor))
	if _, ok := voiceEngines[request.Engine]; !ok {
		writeSpeechError(w, Invalid("engine is not supported"), meta.TraceID)
		return
	}
	if request.Executor == "" {
		writeSpeechError(w, Invalid("executor is required"), meta.TraceID)
		return
	}
	if profile.State != VoiceProfileActive {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidState, "voice profile is not active",
		), meta.TraceID)
		return
	}
	if code, message := profile.Authorization.Valid(timeNowUTC()); code != "" {
		writeSpeechError(w, VoiceProfileError(code, message), meta.TraceID)
		return
	}
	if request.Engine == VoiceEngineVoxCPM2 {
		config, idempotencyKey, err := s.normalizeVoxCPMTrainingConfig(
			r.Context(), meta, profile, request.Executor, request.IdempotencyKey, request.Config,
		)
		if err != nil {
			writeSpeechError(w, err, meta.TraceID)
			return
		}
		request.Config = config
		request.IdempotencyKey = idempotencyKey
	}
	now := timeNowUTC()
	job := TrainingJob{
		ID:             uuid.NewString(),
		TenantID:       meta.TenantID,
		ProfileID:      profile.ID,
		Engine:         request.Engine,
		Executor:       request.Executor,
		IdempotencyKey: request.IdempotencyKey,
		Status:         TrainingQueued,
		Config:         cloneMap(request.Config),
		CreatedBy:      meta.UserID,
		CreatedAt:      now,
		UpdatedAt:      now,
	}
	saved, err := s.voices.CreateTrainingJob(r.Context(), job)
	if err != nil {
		if errors.Is(err, ErrVoiceDuplicate) {
			writeSpeechError(w, VoiceProfileError(
				CodeVoiceTrainingDuplicate,
				"an identical training request was already submitted; retry with a new idempotency key only after changing the request",
			), meta.TraceID)
			return
		}
		writeSpeechError(w, Unavailable("voice training job could not be stored"), meta.TraceID)
		return
	}
	saved, dispatchErr := s.dispatchVoiceTraining(meta, saved)
	if dispatchErr != nil {
		writeSpeechError(w, dispatchErr, meta.TraceID)
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: profile.ID,
		Action:    "voice.training.create",
		Decision:  "allow",
		Metadata:  map[string]any{"training_job_id": saved.ID, "engine": saved.Engine},
	})
	writeJSON(w, http.StatusCreated, map[string]any{"training_job": saved})
}

const CodeVoiceTrainingDatasetRequired = "VOICE_TRAINING_DATASET_REQUIRED"

func (s *Service) normalizeVoxCPMTrainingConfig(
	ctx context.Context,
	meta Meta,
	profile VoiceProfile,
	executor string,
	requestKey string,
	input map[string]any,
) (map[string]any, string, error) {
	if executor != "voxcpm2_lora" && executor != "local_gpu" && executor != "voxcpm2" {
		return nil, "", VoiceProfileError(
			CodeVoiceInvalidRequestValue,
			"VoxCPM2 training executor must be voxcpm2_lora or local_gpu",
		)
	}
	config := cloneMap(input)
	if config == nil {
		config = map[string]any{}
	}
	if dryRun, _ := config["dry_run"].(bool); dryRun {
		return nil, "", Invalid("dry-run is not accepted as real training")
	}
	referenceID := strings.TrimSpace(stringValue(config["reference_asset_id"]))
	if referenceID == "" {
		referenceID = profile.ReferenceAssetID
	}
	if referenceID != profile.ReferenceAssetID {
		return nil, "", VoiceProfileError(
			CodeVoiceInvalidReference,
			"training reference audio must be the authorized Profile reference asset",
		)
	}
	language := strings.TrimSpace(stringValue(config["language"]))
	if language == "" {
		language = "zh"
	}
	transcript := strings.TrimSpace(stringValue(config["transcript"]))
	rawSamples, _ := config["samples"].([]any)
	datasetIDs := anyStringSlice(config["dataset_asset_ids"])
	if len(rawSamples) == 0 {
		if len(datasetIDs) == 0 {
			return nil, "", VoiceProfileError(
				CodeVoiceTrainingDatasetRequired,
				"LoRA training needs uploaded samples with transcripts; one reference "+
					"audio clip only supports zero-shot inference",
			)
		}
		if transcript == "" {
			return nil, "", VoiceProfileError(
				CodeVoiceTrainingDatasetRequired,
				"LoRA training samples require a transcript for each uploaded clip",
			)
		}
		for _, assetID := range datasetIDs {
			rawSamples = append(rawSamples, map[string]any{
				"asset_id": assetID, "transcript": transcript, "language": language,
			})
		}
	}
	if len(rawSamples) > 2000 {
		return nil, "", Invalid("at most 2000 training samples are supported")
	}
	samples := make([]any, 0, len(rawSamples))
	seen := map[string]struct{}{}
	for index, raw := range rawSamples {
		sample, ok := raw.(map[string]any)
		if !ok {
			return nil, "", Invalid("training samples are invalid")
		}
		assetID := strings.TrimSpace(stringValue(sample["asset_id"]))
		if assetID == "" {
			return nil, "", Invalid("each training sample must identify an asset")
		}
		if _, duplicate := seen[assetID]; duplicate {
			return nil, "", Invalid("training sample assets must be unique")
		}
		seen[assetID] = struct{}{}
		sampleText := strings.TrimSpace(stringValue(sample["transcript"]))
		if sampleText == "" {
			sampleText = transcript
		}
		if sampleText == "" {
			return nil, "", VoiceProfileError(
				CodeVoiceTrainingDatasetRequired,
				fmt.Sprintf("training sample %d has no transcript", index),
			)
		}
		audio, err := s.assets.Get(ctx, meta.TenantID, assetID)
		if err != nil || audio.Kind != asset.KindAudioInput ||
			asset.FormatForContentType(audio.ContentType) == "" {
			return nil, "", VoiceProfileError(
				CodeVoiceInvalidTrainingSampleID,
				fmt.Sprintf("training sample %d is not an available audio asset in this tenant", index),
			)
		}
		sampleLanguage := strings.TrimSpace(stringValue(sample["language"]))
		if sampleLanguage == "" {
			sampleLanguage = language
		}
		samples = append(samples, map[string]any{
			"index": index, "asset_id": audio.ID, "sha256": audio.SHA256,
			"transcript": sampleText, "language": sampleLanguage,
		})
	}
	hyperparameters := map[string]any{}
	if raw, ok := config["hyperparameters"].(map[string]any); ok {
		hyperparameters = cloneMap(raw)
	}
	for _, key := range []string{
		"steps", "batch_size", "grad_accum", "learning_rate", "lora_r",
		"lora_alpha", "save_interval", "val_ratio",
	} {
		if value, exists := config[key]; exists {
			hyperparameters[key] = value
		}
	}
	canonical, _ := json.Marshal(map[string]any{
		"profile_id": profile.ID, "reference_asset_id": referenceID,
		"samples": samples, "language": language, "hyperparameters": hyperparameters,
	})
	sum := sha256.Sum256(canonical)
	idempotencyKey := strings.TrimSpace(requestKey)
	if idempotencyKey == "" {
		idempotencyKey = strings.TrimSpace(stringValue(config["idempotency_key"]))
	}
	if idempotencyKey == "" {
		if meta.RequestID != "" {
			idempotencyKey = "request:" + meta.RequestID
		} else {
			idempotencyKey = fmt.Sprintf("config:%x", sum)
		}
	}
	return map[string]any{
		"reference_asset_id": referenceID,
		"dataset_asset_ids":  datasetIDs,
		"samples":            samples,
		"language":           language,
		"framework":          firstVoiceValue(stringValue(config["framework"]), VoiceEngineVoxCPM2),
		"framework_version":  stringValue(config["framework_version"]),
		"hyperparameters":    hyperparameters,
		"authorization": map[string]any{
			"status": profile.Authorization.Status, "source": profile.Authorization.Source,
			"evidence_asset_id": profile.Authorization.EvidenceAssetID,
			"expires_at":        profile.Authorization.ExpiresAt,
		},
	}, idempotencyKey, nil
}

func stringValue(value any) string {
	text, _ := value.(string)
	return text
}

func anyStringSlice(value any) []string {
	raw, _ := value.([]any)
	out := make([]string, 0, len(raw))
	for _, item := range raw {
		text := strings.TrimSpace(stringValue(item))
		if text != "" {
			out = append(out, text)
		}
	}
	return out
}

func firstVoiceValue(values ...string) string {
	for _, value := range values {
		if strings.TrimSpace(value) != "" {
			return strings.TrimSpace(value)
		}
	}
	return ""
}

func (s *Service) updateVoiceTrainingJob(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	if s.trainer != nil {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidTrainingState,
			"training state is controlled by the configured worker",
		), meta.TraceID)
		return
	}
	job, err := s.voices.GetTrainingJob(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceModelNotFound, "training job not found")
		return
	}
	var request UpdateVoiceTrainingJobRequest
	if err := decodeJSON(w, r, &request); err != nil {
		writeSpeechError(w, Invalid("invalid JSON request"), meta.TraceID)
		return
	}
	request.Status = strings.ToLower(strings.TrimSpace(request.Status))
	if !validTrainingTransition(job.Status, request.Status) {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidTrainingState,
			"training status transition is not allowed",
		), meta.TraceID)
		return
	}
	if request.Progress < 0 || request.Progress > 100 {
		writeSpeechError(w, Invalid("progress must be between 0 and 100"), meta.TraceID)
		return
	}
	now := timeNowUTC()
	job.Status = request.Status
	job.Progress = request.Progress
	job.ErrorCode = strings.TrimSpace(request.ErrorCode)
	job.Error = strings.TrimSpace(request.Error)
	job.Metrics = cloneMap(request.Metrics)
	job.UpdatedAt = now
	if request.Status == TrainingRunning && job.StartedAt == nil {
		job.StartedAt = &now
	}
	if request.Status == TrainingSucceeded || request.Status == TrainingFailed ||
		request.Status == TrainingCancelled {
		job.FinishedAt = &now
		if request.Status == TrainingSucceeded {
			job.Progress = 100
		}
	}
	saved, err := s.voices.UpdateTrainingJob(r.Context(), job)
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceModelNotFound, "training job not found")
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: saved.ProfileID,
		Action:    "voice.training.update",
		Decision:  "allow",
		Metadata:  map[string]any{"training_job_id": saved.ID, "status": saved.Status},
	})
	writeJSON(w, http.StatusOK, map[string]any{"training_job": saved})
}

func (s *Service) getVoiceTrainingJob(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	job, err := s.voices.GetTrainingJob(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceModelNotFound, "training job not found")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"training_job": job})
}

func (s *Service) cancelVoiceTrainingJob(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	job, err := s.voices.GetTrainingJob(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceModelNotFound, "training job not found")
		return
	}
	if job.Status != TrainingQueued && job.Status != TrainingRunning {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidTrainingState, "only queued or running training jobs can be cancelled",
		), meta.TraceID)
		return
	}
	canceller, supported := s.trainer.(VoiceTrainingCanceller)
	if !supported {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceEngineUnavailable,
			"the configured training executor does not expose cancellation",
		), meta.TraceID)
		return
	}
	cancelCtx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
	defer cancel()
	if err := canceller.Cancel(cancelCtx, job.ID); err != nil {
		writeSpeechError(w, err, meta.TraceID)
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: job.ProfileID,
		Action:    "voice.training.cancel.request",
		Decision:  "allow",
		Metadata: map[string]any{
			"training_job_id": job.ID,
			"status":          job.Status,
		},
	})
	writeJSON(w, http.StatusAccepted, map[string]any{
		"training_job": job, "cancellation_requested": true,
	})
}

func (s *Service) listVoiceAudit(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	limit := 100
	if raw := strings.TrimSpace(r.URL.Query().Get("limit")); raw != "" {
		if parsed, err := strconv.Atoi(raw); err == nil {
			limit = parsed
		}
	}
	events, err := s.voices.ListAudit(
		r.Context(), meta.TenantID, strings.TrimSpace(r.URL.Query().Get("profile_id")), limit,
	)
	if err != nil {
		writeSpeechError(w, Unavailable("voice audit could not be listed"), meta.TraceID)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"events": events})
}

func (s *Service) resolveVoice(
	ctx context.Context, meta Meta, request TTSRequest,
) (VoiceSelection, error) {
	modelVersionID := strings.TrimSpace(request.VoiceModelVersionID)
	if modelVersionID == "" {
		modelVersionID = strings.TrimSpace(request.VoiceModelID)
	}
	if modelVersionID == "" {
		return VoiceSelection{}, nil
	}
	profileHint := strings.TrimSpace(request.VoiceProfileID)
	if profileHint == "" {
		// Compatibility for the first contract draft, where the caller put the
		// profile ID in the legacy voice field. New adapters always send
		// voice_profile_id.
		profileHint = strings.TrimSpace(request.Voice)
	}
	productID := strings.TrimSpace(request.ProductID)
	if productID == "" {
		return VoiceSelection{}, Invalid("product_id is required with voice_model_id")
	}
	permission := strings.ToLower(strings.TrimSpace(request.Operation))
	if permission == "" {
		permission = VoicePermissionInference
	}
	if permission != VoicePermissionInference && permission != VoicePermissionPreview {
		return VoiceSelection{}, Invalid("operation must be preview or inference")
	}
	scope := VoiceScope{
		AccountID: strings.TrimSpace(request.AccountID),
		PersonaID: strings.TrimSpace(request.PersonaID),
		ProjectID: strings.TrimSpace(request.ProjectID),
	}
	profiles, err := s.voices.ListProfiles(ctx, meta.TenantID)
	if err != nil {
		return VoiceSelection{}, Unavailable("voice catalog is unavailable")
	}
	var profile VoiceProfile
	found := false
	for _, candidate := range profiles {
		if candidate.ID == profileHint || profileHint == "" {
			versions, listErr := s.voices.ListVersions(ctx, meta.TenantID, candidate.ID)
			if listErr != nil {
				return VoiceSelection{}, Unavailable("voice catalog is unavailable")
			}
			for _, version := range versions {
				if version.ID == modelVersionID {
					profile = candidate
					found = true
					break
				}
			}
		}
		if found {
			break
		}
	}
	if !found {
		return VoiceSelection{}, VoiceProfileError(CodeVoiceModelNotFound, "voice model version not found")
	}
	if profile.State != VoiceProfileActive {
		return VoiceSelection{}, VoiceProfileError(CodeVoiceInvalidState, "voice profile is not active")
	}
	if !profileScopeMatches(profile, scope) {
		return VoiceSelection{}, VoiceProfileError(
			CodeVoiceScopeForbidden, "persona, account or project does not match the voice profile scope",
		)
	}
	if code, message := profile.Authorization.Valid(timeNowUTC()); code != "" {
		return VoiceSelection{}, VoiceProfileError(code, message)
	}
	version, err := s.voices.GetVersion(ctx, meta.TenantID, profile.ID, modelVersionID)
	if err != nil {
		return VoiceSelection{}, VoiceProfileError(CodeVoiceModelNotFound, "voice model version not found")
	}
	if version.Status != VoiceModelPublished {
		return VoiceSelection{}, VoiceProfileError(
			CodeVoiceModelNotPublished, "voice model version is not published",
		)
	}
	grants, err := s.voices.ListGrants(ctx, meta.TenantID, profile.ID)
	if err != nil {
		return VoiceSelection{}, Unavailable("voice grants are unavailable")
	}
	now := timeNowUTC()
	for _, grant := range grants {
		if grant.Matches(meta.TenantID, productID, scope, permission, now) {
			return VoiceSelection{Profile: profile, Version: version, Grant: grant}, nil
		}
	}
	return VoiceSelection{}, VoiceProfileError(
		CodeVoiceProductForbidden, "product is not authorized to use this voice",
	)
}

func (s *Service) auditVoice(ctx context.Context, meta Meta, event VoiceAuditEvent) {
	if s.voices == nil {
		return
	}
	event.ID = uuid.NewString()
	event.TenantID = meta.TenantID
	event.ActorID = meta.UserID
	event.TraceID = meta.TraceID
	if event.CreatedAt.IsZero() {
		event.CreatedAt = timeNowUTC()
	}
	auditCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	if err := s.voices.RecordAudit(auditCtx, event); err != nil && s.logger != nil {
		s.logger.Warn("record voice audit failed", "error", err)
	}
}

func (s *Service) auditVoiceDenied(
	ctx context.Context, meta Meta, request TTSRequest, err error,
) {
	code := ""
	var speechErr *Error
	if errors.As(err, &speechErr) {
		code = speechErr.Code
	}
	modelVersionID := strings.TrimSpace(request.VoiceModelVersionID)
	if modelVersionID == "" {
		modelVersionID = strings.TrimSpace(request.VoiceModelID)
	}
	s.auditVoice(ctx, meta, VoiceAuditEvent{
		ModelVersionID: modelVersionID,
		ProductID:      strings.TrimSpace(request.ProductID),
		Action:         "voice.tts." + ttsOperation(request),
		Decision:       "deny",
		ErrorCode:      code,
	})
}

func ttsOperation(request TTSRequest) string {
	operation := strings.ToLower(strings.TrimSpace(request.Operation))
	if operation == VoicePermissionPreview {
		return VoicePermissionPreview
	}
	return VoicePermissionInference
}

func writeVoiceStoreError(
	w http.ResponseWriter, err error, traceID, code, message string,
) {
	if errors.Is(err, ErrVoiceNotFound) {
		writeSpeechError(w, VoiceProfileError(code, message), traceID)
		return
	}
	var speechErr *Error
	if errors.As(err, &speechErr) {
		writeSpeechError(w, speechErr, traceID)
		return
	}
	writeSpeechError(w, Unavailable("voice service is unavailable"), traceID)
}

func validTrainingTransition(current, next string) bool {
	switch next {
	case TrainingQueued, TrainingRunning, TrainingSucceeded, TrainingFailed, TrainingCancelled:
	default:
		return false
	}
	switch current {
	case TrainingQueued:
		return next == TrainingRunning || next == TrainingFailed || next == TrainingCancelled
	case TrainingRunning:
		return next == TrainingSucceeded || next == TrainingFailed || next == TrainingCancelled
	case TrainingSucceeded, TrainingFailed, TrainingCancelled:
		return false
	}
	return false
}
