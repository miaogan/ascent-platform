package speech

import (
	"context"
	"fmt"
	"net/http"
	"sort"
	"strings"
	"time"

	"github.com/google/uuid"
)

type VoiceParameterProperty struct {
	Type        string   `json:"type"`
	Title       string   `json:"title"`
	Description string   `json:"description,omitempty"`
	Default     any      `json:"default,omitempty"`
	Minimum     any      `json:"minimum,omitempty"`
	Maximum     any      `json:"maximum,omitempty"`
	Enum        []string `json:"enum,omitempty"`
}

type VoiceParameterSchema struct {
	Type       string                            `json:"type"`
	Required   []string                          `json:"required,omitempty"`
	Properties map[string]VoiceParameterProperty `json:"properties"`
}

type VoiceModeCapability struct {
	Available  bool                 `json:"available"`
	Reason     string               `json:"reason,omitempty"`
	Parameters VoiceParameterSchema `json:"parameters"`
}

type VoiceEngineCapability struct {
	Engine   string                         `json:"engine"`
	Label    string                         `json:"label"`
	Primary  bool                           `json:"primary"`
	Advanced bool                           `json:"advanced"`
	Device   string                         `json:"device,omitempty"`
	Modes    map[string]VoiceModeCapability `json:"modes"`
}

type VoiceCapabilityResponse struct {
	DefaultEngine string                  `json:"default_engine"`
	Engines       []VoiceEngineCapability `json:"engines"`
}

type VoiceArtifact struct {
	AssetID             string    `json:"asset_id"`
	FileName            string    `json:"file_name"`
	ContentType         string    `json:"content_type"`
	SizeBytes           int64     `json:"size_bytes"`
	SHA256              string    `json:"sha256"`
	CreatedAt           time.Time `json:"created_at"`
	VoiceProfileID      string    `json:"voice_profile_id"`
	VoiceModelVersionID string    `json:"voice_model_version_id,omitempty"`
	Version             int       `json:"version,omitempty"`
	TrainingJobID       string    `json:"training_job_id,omitempty"`
	Engine              string    `json:"engine,omitempty"`
	Mode                string    `json:"mode,omitempty"`
	Completeness        string    `json:"completeness"`
	Problem             string    `json:"problem,omitempty"`
}

type VoiceArchiveRecord struct {
	ArchiveID        string             `json:"archive_id"`
	ProfileID        string             `json:"voice_profile_id"`
	Reason           string             `json:"reason"`
	Authorization    VoiceAuthorization `json:"authorization"`
	ReferenceAssetID string             `json:"reference_asset_id"`
	ReferenceSource  string             `json:"reference_source"`
	AccountID        string             `json:"account_id,omitempty"`
	PersonaID        string             `json:"persona_id,omitempty"`
	ProjectID        string             `json:"project_id,omitempty"`
	ArtifactIDs      []string           `json:"artifact_ids"`
	ModelVersionIDs  []string           `json:"model_version_ids"`
	GrantIDs         []string           `json:"grant_ids"`
	TrainingJobIDs   []string           `json:"training_job_ids"`
	CreatedBy        string             `json:"created_by"`
	CreatedAt        time.Time          `json:"created_at"`
	RestoreRule      string             `json:"restore_rule"`
}

type VoiceTrainingLog struct {
	TrainingJobID string            `json:"training_job_id"`
	Status        string            `json:"status"`
	Progress      int               `json:"progress"`
	Executor      string            `json:"executor"`
	ErrorCode     string            `json:"error_code,omitempty"`
	Error         string            `json:"error,omitempty"`
	Summary       string            `json:"summary"`
	StartedAt     *time.Time        `json:"started_at,omitempty"`
	FinishedAt    *time.Time        `json:"finished_at,omitempty"`
	UpdatedAt     time.Time         `json:"updated_at"`
	Events        []VoiceAuditEvent `json:"events"`
}

type AuthorizedVoice struct {
	VoiceProfileID      string     `json:"voice_profile_id"`
	VoiceModelVersionID string     `json:"voice_model_version_id"`
	Version             int        `json:"version"`
	Name                string     `json:"name"`
	Description         string     `json:"description,omitempty"`
	Engine              string     `json:"engine"`
	AccountID           string     `json:"account_id,omitempty"`
	PersonaID           string     `json:"persona_id,omitempty"`
	ProjectID           string     `json:"project_id,omitempty"`
	ProductID           string     `json:"product_id"`
	PublishedAt         *time.Time `json:"published_at,omitempty"`
}

type ArchiveVoiceRequest struct {
	Reason string `json:"reason"`
}

type RollbackVoiceRequest struct {
	Reason string `json:"reason"`
}

func (s *Service) voiceCapabilities(w http.ResponseWriter, r *http.Request) {
	_, ok := s.authorize(w, r)
	if !ok {
		return
	}
	health := map[string]EngineHealth{}
	if routed, ok := s.provider.(*RoutedProvider); ok && routed.Voice != nil {
		health = routed.Voice.Health(r.Context())
	}
	engineCapability := func(engine string) (bool, string, string) {
		item, configured := health[engine]
		if !configured || !item.Configured {
			return false, "engine endpoint is not configured", ""
		}
		if !item.Ready {
			reason := strings.TrimSpace(item.Reason)
			if reason == "" {
				reason = "engine health check did not report ready"
			}
			return false, reason, item.Device
		}
		return true, "", item.Device
	}

	voxReady, voxReason, voxDevice := engineCapability(VoiceEngineVoxCPM2)
	cosyReady, cosyReason, cosyDevice := engineCapability(VoiceEngineCosyVoice)
	rvcReady, rvcReason, rvcDevice := engineCapability(VoiceEngineRVC)
	trainingReason := ""
	trainingReady := s.trainer != nil
	if ready, ok := s.trainer.(interface{ Ready() bool }); ok {
		trainingReady = trainingReady && ready.Ready()
	}
	if !trainingReady {
		trainingReason = "voice training executor is not configured"
	}

	caps := VoiceCapabilityResponse{
		DefaultEngine: VoiceEngineVoxCPM2,
		Engines: []VoiceEngineCapability{
			{
				Engine: VoiceEngineVoxCPM2, Label: "VoxCPM2", Primary: true,
				Device: voxDevice,
				Modes: map[string]VoiceModeCapability{
					VoiceModeZeroShot: {
						Available: voxReady,
						Reason:    firstNonEmpty(voxReason),
						Parameters: VoiceParameterSchema{
							Type: "object",
							Properties: map[string]VoiceParameterProperty{
								"speed": {
									Type: "number", Title: "语速", Default: 1.0,
									Minimum: 0.5, Maximum: 2.0,
								},
								"output_format": {
									Type: "string", Title: "输出格式", Default: "wav",
									Enum: []string{"wav", "mp3", "flac"},
								},
							},
						},
					},
					VoiceModeTrained: {
						Available: voxReady && trainingReady,
						Reason:    firstNonEmpty(voxReason, trainingReason),
						Parameters: VoiceParameterSchema{
							Type: "object",
							Properties: map[string]VoiceParameterProperty{
								"steps": {
									Type: "integer", Title: "训练步数", Default: 5000,
									Minimum: 100, Maximum: 200000,
								},
								"learning_rate": {
									Type: "number", Title: "学习率", Default: 0.0001,
									Minimum: 0.000001, Maximum: 0.1,
								},
								"batch_size": {
									Type: "integer", Title: "批大小", Default: 1,
									Minimum: 1, Maximum: 64,
								},
							},
						},
					},
				},
			},
			{
				Engine: VoiceEngineCosyVoice, Label: "CosyVoice2", Advanced: true,
				Device: cosyDevice,
				Modes: map[string]VoiceModeCapability{
					VoiceModeZeroShot: {
						Available: cosyReady,
						Reason:    firstNonEmpty(cosyReason),
						Parameters: VoiceParameterSchema{
							Type: "object",
							Properties: map[string]VoiceParameterProperty{
								"speed": {
									Type: "number", Title: "语速", Default: 1.0,
									Minimum: 0.5, Maximum: 2.0,
								},
							},
						},
					},
				},
			},
			{
				Engine: VoiceEngineRVC, Label: "RVC 歌声转换", Advanced: true,
				Device: rvcDevice,
				Modes: map[string]VoiceModeCapability{
					"singing_conversion": {
						Available: rvcReady,
						Reason:    firstNonEmpty(rvcReason),
						Parameters: VoiceParameterSchema{
							Type: "object",
							Properties: map[string]VoiceParameterProperty{
								"pitch_shift": {
									Type: "integer", Title: "移调（半音）", Default: 0,
									Minimum: -24, Maximum: 24,
								},
							},
						},
					},
				},
			},
		},
	}
	writeJSON(w, http.StatusOK, caps)
}

func (s *Service) listVoiceTrainingJobs(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profileID := strings.TrimSpace(r.URL.Query().Get("profile_id"))
	if profileID != "" {
		if _, err := s.voices.GetProfile(r.Context(), meta.TenantID, profileID); err != nil {
			writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
			return
		}
	}
	jobs, err := s.voices.ListTrainingJobs(r.Context(), meta.TenantID, profileID)
	if err != nil {
		writeSpeechError(w, Unavailable("voice training jobs could not be listed"), meta.TraceID)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"training_jobs": jobs})
}

func (s *Service) listAuthorizedVoices(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	productID := strings.TrimSpace(r.URL.Query().Get("product_id"))
	if productID == "" {
		writeSpeechError(w, Invalid("product_id is required"), meta.TraceID)
		return
	}
	scope := VoiceScope{
		AccountID: strings.TrimSpace(r.URL.Query().Get("account_id")),
		PersonaID: strings.TrimSpace(r.URL.Query().Get("persona_id")),
		ProjectID: strings.TrimSpace(r.URL.Query().Get("project_id")),
	}
	profiles, err := s.voices.ListProfiles(r.Context(), meta.TenantID)
	if err != nil {
		writeSpeechError(w, Unavailable("voice profiles could not be listed"), meta.TraceID)
		return
	}
	now := timeNowUTC()
	available := make([]AuthorizedVoice, 0)
	for _, profile := range profiles {
		if profile.State != VoiceProfileActive || !profileScopeMatches(profile, scope) {
			continue
		}
		if code, _ := profile.Authorization.Valid(now); code != "" {
			continue
		}
		grants, listErr := s.voices.ListGrants(r.Context(), meta.TenantID, profile.ID)
		if listErr != nil {
			writeSpeechError(w, Unavailable("voice grants could not be listed"), meta.TraceID)
			return
		}
		allowed := false
		for _, grant := range grants {
			if grant.Matches(
				meta.TenantID, productID, scope, VoicePermissionPreview, now,
			) || grant.Matches(
				meta.TenantID, productID, scope, VoicePermissionInference, now,
			) {
				allowed = true
				break
			}
		}
		if !allowed {
			continue
		}
		versions, listErr := s.voices.ListVersions(r.Context(), meta.TenantID, profile.ID)
		if listErr != nil {
			writeSpeechError(w, Unavailable("voice model versions could not be listed"), meta.TraceID)
			return
		}
		for _, version := range versions {
			if version.Status != VoiceModelPublished {
				continue
			}
			available = append(available, AuthorizedVoice{
				VoiceProfileID: profile.ID, VoiceModelVersionID: version.ID,
				Version: version.Version, Name: profile.Name,
				Description: profile.Description, Engine: version.Engine,
				AccountID: profile.AccountID, PersonaID: profile.PersonaID,
				ProjectID: profile.ProjectID, ProductID: productID,
				PublishedAt: version.PublishedAt,
			})
			break
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"voices": available})
}

func (s *Service) getVoiceTrainingLog(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	job, err := s.voices.GetTrainingJob(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceModelNotFound, "training job not found")
		return
	}
	audit, err := s.voices.ListAudit(r.Context(), meta.TenantID, job.ProfileID, 500)
	if err != nil {
		writeSpeechError(w, Unavailable("voice training timeline could not be listed"), meta.TraceID)
		return
	}
	events := make([]VoiceAuditEvent, 0)
	for _, event := range audit {
		if !strings.HasPrefix(event.Action, "voice.training.") {
			continue
		}
		if value, _ := event.Metadata["training_job_id"].(string); value == job.ID {
			events = append(events, event)
		}
	}
	summary := fmt.Sprintf("%s · %s · %d%%", job.Engine, job.Status, job.Progress)
	if job.ErrorCode != "" {
		summary += " · " + job.ErrorCode
	}
	if job.Error != "" {
		summary += " · " + job.Error
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"training_log": VoiceTrainingLog{
			TrainingJobID: job.ID, Status: job.Status, Progress: job.Progress,
			Executor: job.Executor, ErrorCode: job.ErrorCode, Error: job.Error,
			Summary: summary, StartedAt: job.StartedAt, FinishedAt: job.FinishedAt,
			UpdatedAt: job.UpdatedAt, Events: events,
		},
	})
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
	if s.trainer != nil {
		canceller, supported := s.trainer.(VoiceTrainingCanceller)
		if !supported {
			writeSpeechError(w, VoiceProfileError(
				CodeVoiceInvalidTrainingState,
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
			ProfileID: job.ProfileID, Action: "voice.training.cancel.request",
			Decision: "allow", Metadata: map[string]any{
				"training_job_id": job.ID, "status": job.Status,
			},
		})
		writeJSON(w, http.StatusAccepted, map[string]any{
			"training_job": job, "cancellation_requested": true,
		})
		return
	}
	now := timeNowUTC()
	job.Status = TrainingCancelled
	job.ErrorCode = ""
	job.Error = ""
	job.UpdatedAt = now
	job.FinishedAt = &now
	updated, err := s.voices.UpdateTrainingJob(r.Context(), job)
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceModelNotFound, "training job not found")
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: updated.ProfileID, Action: "voice.training.update",
		Decision: "allow", Metadata: map[string]any{
			"training_job_id": updated.ID, "status": updated.Status,
			"cancellation_requested": true,
		},
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"training_job": updated, "cancellation_requested": true,
	})
}

func (s *Service) listVoiceArtifacts(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profileID := strings.TrimSpace(r.URL.Query().Get("profile_id"))
	profiles, err := s.voices.ListProfiles(r.Context(), meta.TenantID)
	if err != nil {
		writeSpeechError(w, Unavailable("voice profiles could not be listed"), meta.TraceID)
		return
	}
	if profileID != "" {
		profiles = filterVoiceProfiles(profiles, profileID)
		if len(profiles) == 0 {
			writeSpeechError(w, VoiceProfileError(
				CodeVoiceNotFound, "voice profile not found",
			), meta.TraceID)
			return
		}
	}

	artifacts := make([]VoiceArtifact, 0)
	seen := map[string]struct{}{}
	for _, profile := range profiles {
		versions, listErr := s.voices.ListVersions(r.Context(), meta.TenantID, profile.ID)
		if listErr != nil {
			writeSpeechError(w, Unavailable("voice model versions could not be listed"), meta.TraceID)
			return
		}
		for _, version := range versions {
			if version.ArtifactAssetID == "" {
				continue
			}
			artifact := s.voiceArtifact(r.Context(), meta.TenantID, version.ArtifactAssetID)
			artifact.VoiceProfileID = profile.ID
			artifact.VoiceModelVersionID = version.ID
			artifact.Version = version.Version
			artifact.TrainingJobID = version.TrainingJobID
			artifact.Engine = version.Engine
			artifact.Mode = version.Mode
			artifacts = append(artifacts, artifact)
			seen[version.ArtifactAssetID] = struct{}{}
		}
		jobs, listErr := s.voices.ListTrainingJobs(r.Context(), meta.TenantID, profile.ID)
		if listErr != nil {
			writeSpeechError(w, Unavailable("voice training jobs could not be listed"), meta.TraceID)
			return
		}
		for _, job := range jobs {
			artifactID, _ := job.Metrics["artifact_asset_id"].(string)
			artifactID = strings.TrimSpace(artifactID)
			if artifactID == "" {
				continue
			}
			if _, exists := seen[artifactID]; exists {
				continue
			}
			artifact := s.voiceArtifact(r.Context(), meta.TenantID, artifactID)
			artifact.VoiceProfileID = profile.ID
			artifact.TrainingJobID = job.ID
			artifact.Engine = job.Engine
			artifact.Mode = VoiceModeTrained
			artifacts = append(artifacts, artifact)
			seen[artifactID] = struct{}{}
		}
	}
	sort.Slice(artifacts, func(i, j int) bool {
		return artifacts[i].CreatedAt.After(artifacts[j].CreatedAt)
	})
	writeJSON(w, http.StatusOK, map[string]any{"artifacts": artifacts})
}

func (s *Service) voiceArtifact(ctx context.Context, tenantID, id string) VoiceArtifact {
	meta, err := s.assets.Get(ctx, tenantID, id)
	if err != nil {
		return VoiceArtifact{
			AssetID: id, Completeness: "missing",
			Problem: "artifact metadata is unavailable in this tenant",
		}
	}
	completeness := "complete"
	problem := ""
	if meta.SizeBytes <= 0 || meta.SHA256 == "" {
		completeness = "incomplete"
		problem = "artifact is missing size or SHA-256 metadata"
	}
	return VoiceArtifact{
		AssetID: meta.ID, FileName: meta.FileName, ContentType: meta.ContentType,
		SizeBytes: meta.SizeBytes, SHA256: meta.SHA256, CreatedAt: meta.CreatedAt,
		Completeness: completeness, Problem: problem,
	}
}

func (s *Service) archiveVoiceProfile(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profile, err := s.voices.GetProfile(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	if profile.State != VoiceProfileActive {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidState, "only active voice profiles can be archived",
		), meta.TraceID)
		return
	}
	var request ArchiveVoiceRequest
	_ = decodeJSON(w, r, &request)
	request.Reason = strings.TrimSpace(request.Reason)
	if len([]rune(request.Reason)) > 500 {
		writeSpeechError(w, Invalid("archive reason must be at most 500 characters"), meta.TraceID)
		return
	}
	grants, err := s.voices.ListGrants(r.Context(), meta.TenantID, profile.ID)
	if err != nil {
		writeSpeechError(w, Unavailable("voice grants could not be read"), meta.TraceID)
		return
	}
	versions, err := s.voices.ListVersions(r.Context(), meta.TenantID, profile.ID)
	if err != nil {
		writeSpeechError(w, Unavailable("voice model versions could not be read"), meta.TraceID)
		return
	}
	jobs, err := s.voices.ListTrainingJobs(r.Context(), meta.TenantID, profile.ID)
	if err != nil {
		writeSpeechError(w, Unavailable("voice training jobs could not be read"), meta.TraceID)
		return
	}
	record := VoiceArchiveRecord{
		ArchiveID: uuid.NewString(), ProfileID: profile.ID, Reason: request.Reason,
		Authorization: profile.Authorization, ReferenceAssetID: profile.ReferenceAssetID,
		ReferenceSource: profile.ReferenceSource, AccountID: profile.AccountID,
		PersonaID: profile.PersonaID, ProjectID: profile.ProjectID,
		CreatedBy: meta.UserID, CreatedAt: timeNowUTC(),
		RestoreRule: "management restore only; inference still requires active authorization and a current product grant",
	}
	artifactSeen := map[string]struct{}{}
	for _, version := range versions {
		record.ModelVersionIDs = append(record.ModelVersionIDs, version.ID)
		if version.ArtifactAssetID != "" {
			if _, seen := artifactSeen[version.ArtifactAssetID]; !seen {
				record.ArtifactIDs = append(record.ArtifactIDs, version.ArtifactAssetID)
				artifactSeen[version.ArtifactAssetID] = struct{}{}
			}
		}
	}
	for _, grant := range grants {
		record.GrantIDs = append(record.GrantIDs, grant.ID)
	}
	for _, job := range jobs {
		record.TrainingJobIDs = append(record.TrainingJobIDs, job.ID)
	}
	updated, err := s.voices.SetProfileState(
		r.Context(), meta.TenantID, profile.ID, VoiceProfileArchived, timeNowUTC(),
	)
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: profile.ID, Action: "voice.profile.archive", Decision: "allow",
		Metadata: map[string]any{
			"archive_id":         record.ArchiveID,
			"reason":             record.Reason,
			"reference_asset_id": record.ReferenceAssetID,
			"reference_source":   record.ReferenceSource,
			"account_id":         record.AccountID,
			"persona_id":         record.PersonaID,
			"project_id":         record.ProjectID,
			"artifact_ids":       record.ArtifactIDs,
			"model_version_ids":  record.ModelVersionIDs,
			"grant_ids":          record.GrantIDs,
			"training_job_ids":   record.TrainingJobIDs,
			"authorization":      record.Authorization.Status,
			"restore_rule":       record.RestoreRule,
		},
	})
	writeJSON(w, http.StatusOK, map[string]any{"profile": updated, "archive": record})
}

func (s *Service) revokeVoiceGrant(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profileID := r.PathValue("id")
	if _, err := s.voices.GetProfile(r.Context(), meta.TenantID, profileID); err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	grantID := r.PathValue("grantID")
	if err := s.voices.DeleteGrant(r.Context(), meta.TenantID, profileID, grantID); err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceModelNotFound, "voice grant not found")
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: profileID, Action: "voice.grant.revoke", Decision: "allow",
		Metadata: map[string]any{"grant_id": grantID},
	})
	w.WriteHeader(http.StatusNoContent)
}

func (s *Service) restoreVoiceProfile(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profile, err := s.voices.GetProfile(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	if profile.State != VoiceProfileArchived {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidState, "voice profile is not archived",
		), meta.TraceID)
		return
	}
	audit, err := s.voices.ListAudit(r.Context(), meta.TenantID, profile.ID, 500)
	if err != nil {
		writeSpeechError(w, Unavailable("voice archive record could not be read"), meta.TraceID)
		return
	}
	archiveID := ""
	for _, event := range audit {
		if event.Action != "voice.profile.archive" {
			continue
		}
		if value, _ := event.Metadata["archive_id"].(string); value != "" {
			archiveID = value
			break
		}
	}
	updated, err := s.voices.SetProfileState(
		r.Context(), meta.TenantID, profile.ID, VoiceProfileActive, timeNowUTC(),
	)
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: profile.ID, Action: "voice.profile.restore", Decision: "allow",
		Metadata: map[string]any{"archive_id": archiveID, "restore_rule": "append-only audit"},
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"profile": updated, "archive_id": archiveID, "restored": true,
	})
}

func (s *Service) rollbackVoiceModelVersion(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	profile, err := s.voices.GetProfile(r.Context(), meta.TenantID, r.PathValue("id"))
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceNotFound, "voice profile not found")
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
	target, err := s.voices.GetVersion(
		r.Context(), meta.TenantID, profile.ID, r.PathValue("versionID"),
	)
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceModelNotFound, "voice model version not found")
		return
	}
	if target.Status != VoiceModelPublished && target.Status != VoiceModelRetired {
		writeSpeechError(w, VoiceProfileError(
			CodeVoiceInvalidState, "only a published or retired version can be a rollback target",
		), meta.TraceID)
		return
	}
	var request RollbackVoiceRequest
	_ = decodeJSON(w, r, &request)
	metadata := cloneMap(target.Metadata)
	if metadata == nil {
		metadata = map[string]any{}
	}
	metadata["rollback_from_version_id"] = target.ID
	metadata["rollback_from_version"] = target.Version
	metadata["rollback_reason"] = strings.TrimSpace(request.Reason)
	now := timeNowUTC()
	created, err := s.voices.CreateVersion(r.Context(), VoiceModelVersion{
		ID: uuid.NewString(), TenantID: meta.TenantID, ProfileID: profile.ID,
		Engine: target.Engine, Mode: target.Mode,
		ArtifactAssetID: target.ArtifactAssetID, TrainingJobID: target.TrainingJobID,
		Status: VoiceModelReady, Quality: cloneMap(target.Quality),
		Metadata: metadata, CreatedBy: meta.UserID, CreatedAt: now,
	})
	if err != nil {
		writeSpeechError(w, Unavailable("rollback model version could not be created"), meta.TraceID)
		return
	}
	published, err := s.voices.PublishVersion(
		r.Context(), meta.TenantID, profile.ID, created.ID, meta.UserID,
	)
	if err != nil {
		writeVoiceStoreError(w, err, meta.TraceID, CodeVoiceModelNotFound, "rollback model version could not be published")
		return
	}
	s.auditVoice(r.Context(), meta, VoiceAuditEvent{
		ProfileID: profile.ID, ModelVersionID: published.ID,
		Action: "voice.version.rollback", Decision: "allow",
		Metadata: map[string]any{
			"rollback_from_version_id": target.ID,
			"rollback_from_version":    target.Version,
			"new_version":              published.Version,
			"reason":                   metadata["rollback_reason"],
		},
	})
	writeJSON(w, http.StatusOK, map[string]any{"version": published})
}

func filterVoiceProfiles(items []VoiceProfile, id string) []VoiceProfile {
	for _, item := range items {
		if item.ID == id {
			return []VoiceProfile{item}
		}
	}
	return nil
}

func firstNonEmpty(values ...string) string {
	for _, value := range values {
		if strings.TrimSpace(value) != "" {
			return strings.TrimSpace(value)
		}
	}
	return ""
}
