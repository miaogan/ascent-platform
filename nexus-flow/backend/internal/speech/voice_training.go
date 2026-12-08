package speech

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

type RemoteTrainingStatus struct {
	Status        string         `json:"status"`
	Progress      int            `json:"progress"`
	ErrorCode     string         `json:"error_code,omitempty"`
	Error         string         `json:"error,omitempty"`
	Metrics       map[string]any `json:"metrics,omitempty"`
	LogTail       string         `json:"log_tail,omitempty"`
	ArtifactBytes int64          `json:"artifact_bytes,omitempty"`
	ArtifactReady bool           `json:"artifact_ready,omitempty"`
}

// VoiceTrainer is the worker boundary. Start must reach a real dispatcher; a
// configuration-only implementation is not sufficient.
type VoiceTrainer interface {
	Start(ctx context.Context, job TrainingJob) error
	Status(ctx context.Context, jobID string) (RemoteTrainingStatus, error)
	Artifact(ctx context.Context, jobID string) (io.ReadCloser, int64, error)
}

type VoiceTrainingCanceller interface {
	Cancel(ctx context.Context, jobID string) error
}

type HTTPVoiceTrainer struct {
	baseURL string
	token   string
	client  *http.Client
	assets  asset.Store
	objects store.ObjectStore
}

func NewHTTPVoiceTrainer(baseURL, token string, timeout time.Duration) *HTTPVoiceTrainer {
	if timeout <= 0 {
		timeout = 30 * time.Second
	}
	return &HTTPVoiceTrainer{
		baseURL: strings.TrimRight(strings.TrimSpace(baseURL), "/"),
		token:   strings.TrimSpace(token),
		client:  &http.Client{Timeout: timeout},
	}
}

func (t *HTTPVoiceTrainer) WithAssets(
	assets asset.Store, objects store.ObjectStore,
) *HTTPVoiceTrainer {
	t.assets = assets
	t.objects = objects
	return t
}

func (t *HTTPVoiceTrainer) Start(ctx context.Context, job TrainingJob) error {
	if t == nil || t.baseURL == "" {
		return VoiceProfileError(
			CodeVoiceEngineUnavailable, "voice training dispatcher is not configured",
		)
	}
	var body io.Reader
	var contentType string
	var contentLength int64
	cleanup := func() {}
	if job.Engine == VoiceEngineVoxCPM2 {
		if t.assets == nil || t.objects == nil {
			return VoiceProfileError(
				CodeVoiceEngineUnavailable,
				"voice training asset dispatcher is not configured",
			)
		}
		file, multipartType, multipartSize, err := t.trainingBody(ctx, job)
		if err != nil {
			return err
		}
		body = file
		contentType = multipartType
		contentLength = multipartSize
		cleanup = func() {
			file.Close()
			_ = os.Remove(file.Name())
		}
	} else {
		raw, _ := json.Marshal(map[string]any{
			"job_id": job.ID, "tenant_id": job.TenantID, "profile_id": job.ProfileID,
			"engine": job.Engine, "executor": job.Executor, "config": job.Config,
		})
		body = bytes.NewReader(raw)
		contentType = "application/json"
	}
	defer cleanup()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, t.baseURL+"/v1/training-jobs", body)
	if err != nil {
		return Invalid("voice training request is invalid")
	}
	req.Header.Set("Content-Type", contentType)
	if contentLength > 0 {
		req.ContentLength = contentLength
	}
	if t.token != "" {
		req.Header.Set("Authorization", "Bearer "+t.token)
	}
	resp, err := t.client.Do(req)
	if err != nil {
		return VoiceProfileError(
			CodeVoiceEngineUnavailable, "voice training dispatcher is unavailable",
		)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusAccepted && resp.StatusCode != http.StatusCreated {
		return decodeEngineError(resp, "voice training")
	}
	return nil
}

func (t *HTTPVoiceTrainer) trainingBody(
	ctx context.Context, job TrainingJob,
) (*os.File, string, int64, error) {
	referenceID := strings.TrimSpace(stringValue(job.Config["reference_asset_id"]))
	samples, _ := job.Config["samples"].([]any)
	if referenceID == "" || len(samples) == 0 {
		return nil, "", 0, VoiceProfileError(
			"VOICE_TRAINING_DATASET_REQUIRED",
			"training request is missing its authorized reference or samples",
		)
	}
	reference, err := t.assets.Get(ctx, job.TenantID, referenceID)
	if err != nil {
		return nil, "", 0, VoiceProfileError(
			CodeVoiceInvalidReference, "training reference asset is unavailable",
		)
	}
	file, err := os.CreateTemp("", "ascent-voice-training-*.multipart")
	if err != nil {
		return nil, "", 0, Unavailable("voice training request could not be prepared")
	}
	cleanup := func() {
		file.Close()
		_ = os.Remove(file.Name())
	}
	form := multipart.NewWriter(file)
	metadataSamples := make([]map[string]any, 0, len(samples))
	for index, raw := range samples {
		sample, ok := raw.(map[string]any)
		if !ok {
			cleanup()
			return nil, "", 0, Invalid("voice training sample is invalid")
		}
		assetID := strings.TrimSpace(stringValue(sample["asset_id"]))
		item, err := t.assets.Get(ctx, job.TenantID, assetID)
		if err != nil || item.Kind != asset.KindAudioInput {
			cleanup()
			return nil, "", 0, VoiceProfileError(
				CodeVoiceInvalidTrainingSampleID,
				"voice training sample is unavailable",
			)
		}
		metadataSamples = append(metadataSamples, map[string]any{
			"index": index, "asset_id": item.ID, "sha256": item.SHA256,
			"transcript": stringValue(sample["transcript"]),
			"language":   stringValue(sample["language"]),
		})
		if err := writeAssetPart(
			ctx, form, fmt.Sprintf("sample_%04d", index), item, t.objects,
		); err != nil {
			cleanup()
			return nil, "", 0, Unavailable("voice training sample could not be streamed")
		}
	}
	metadata := map[string]any{
		"job_id": job.ID, "tenant_id": job.TenantID, "profile_id": job.ProfileID,
		"engine": job.Engine, "executor": job.Executor,
		"language":           stringValue(job.Config["language"]),
		"framework":          stringValue(job.Config["framework"]),
		"framework_version":  stringValue(job.Config["framework_version"]),
		"idempotency_key":    job.IdempotencyKey,
		"reference_asset_id": referenceID,
		"reference_sha256":   reference.SHA256,
		"samples":            metadataSamples,
		"hyperparameters":    job.Config["hyperparameters"],
		"authorization":      job.Config["authorization"],
	}
	rawMetadata, err := json.Marshal(metadata)
	if err != nil {
		cleanup()
		return nil, "", 0, Invalid("voice training metadata is invalid")
	}
	if err := form.WriteField("metadata", string(rawMetadata)); err != nil {
		cleanup()
		return nil, "", 0, Unavailable("voice training metadata could not be written")
	}
	if err := writeAssetPart(ctx, form, "reference", reference, t.objects); err != nil {
		cleanup()
		return nil, "", 0, Unavailable("voice training reference could not be streamed")
	}
	contentType := form.FormDataContentType()
	if err := form.Close(); err != nil {
		cleanup()
		return nil, "", 0, Unavailable("voice training request could not be finalized")
	}
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		cleanup()
		return nil, "", 0, Unavailable("voice training request could not be read")
	}
	info, err := file.Stat()
	if err != nil {
		cleanup()
		return nil, "", 0, Unavailable("voice training request could not be measured")
	}
	return file, contentType, info.Size(), nil
}

func (t *HTTPVoiceTrainer) Status(
	ctx context.Context, jobID string,
) (RemoteTrainingStatus, error) {
	var out RemoteTrainingStatus
	target, err := url.JoinPath(t.baseURL, "v1", "training-jobs", jobID)
	if err != nil {
		return out, Unavailable("voice training status URL is invalid")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, target, nil)
	if err != nil {
		return out, err
	}
	t.authorize(req)
	resp, err := t.client.Do(req)
	if err != nil {
		return out, VoiceProfileError(
			CodeVoiceEngineUnavailable, "voice training dispatcher is unavailable",
		)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return out, decodeEngineError(resp, "voice training")
	}
	var envelope struct {
		Job RemoteTrainingStatus `json:"training_job"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&envelope); err != nil {
		return out, VoiceProfileError(
			CodeVoiceEngineRejected, "voice training status response is invalid",
		)
	}
	if n, ok := envelope.Job.Metrics["artifact_bytes"].(float64); ok {
		envelope.Job.ArtifactBytes = int64(n)
	}
	envelope.Job.ArtifactReady = envelope.Job.ArtifactBytes > 0
	if envelope.Job.LogTail != "" {
		if envelope.Job.Metrics == nil {
			envelope.Job.Metrics = map[string]any{}
		}
		envelope.Job.Metrics["log_tail"] = envelope.Job.LogTail
	}
	return envelope.Job, nil
}

func (t *HTTPVoiceTrainer) Artifact(
	ctx context.Context, jobID string,
) (io.ReadCloser, int64, error) {
	target, err := url.JoinPath(t.baseURL, "v1", "training-jobs", jobID, "artifact")
	if err != nil {
		return nil, 0, Unavailable("voice training artifact URL is invalid")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, target, nil)
	if err != nil {
		return nil, 0, err
	}
	t.authorize(req)
	resp, err := t.client.Do(req)
	if err != nil {
		return nil, 0, VoiceProfileError(
			CodeVoiceEngineUnavailable, "voice training artifact download failed",
		)
	}
	if resp.StatusCode != http.StatusOK {
		defer resp.Body.Close()
		return nil, 0, decodeEngineError(resp, "voice training")
	}
	if resp.ContentLength <= 0 || resp.ContentLength > asset.MaxVoiceModelBytes {
		resp.Body.Close()
		return nil, 0, VoiceProfileError(
			CodeVoiceEngineRejected, "voice training artifact size is invalid",
		)
	}
	return resp.Body, resp.ContentLength, nil
}

func (t *HTTPVoiceTrainer) Cancel(ctx context.Context, jobID string) error {
	target, err := url.JoinPath(t.baseURL, "v1", "training-jobs", jobID, "cancel")
	if err != nil {
		return Unavailable("voice training cancel URL is invalid")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, target, nil)
	if err != nil {
		return err
	}
	t.authorize(req)
	resp, err := t.client.Do(req)
	if err != nil {
		return VoiceProfileError(
			CodeVoiceEngineUnavailable, "voice training dispatcher is unavailable",
		)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusAccepted && resp.StatusCode != http.StatusOK &&
		resp.StatusCode != http.StatusNoContent {
		return decodeEngineError(resp, "voice training")
	}
	return nil
}

func (t *HTTPVoiceTrainer) authorize(req *http.Request) {
	if t.token != "" {
		req.Header.Set("Authorization", "Bearer "+t.token)
	}
}

func (t *HTTPVoiceTrainer) Ready() bool {
	return t != nil && strings.TrimSpace(t.baseURL) != ""
}

func (s *Service) dispatchVoiceTraining(meta Meta, job TrainingJob) (TrainingJob, error) {
	if s.trainer == nil {
		return s.failTrainingStart(
			meta, job,
			VoiceProfileError(
				CodeVoiceEngineUnavailable, "voice training dispatcher is not configured",
			),
		)
	}
	startCtx, cancel := context.WithTimeout(context.Background(), 10*time.Minute)
	defer cancel()
	if err := s.trainer.Start(startCtx, job); err != nil {
		now := timeNowUTC()
		job.Status = TrainingFailed
		job.ErrorCode = CodeVoiceEngineUnavailable
		job.Error = err.Error()
		job.FinishedAt = &now
		job.UpdatedAt = now
		failed, updateErr := s.voices.UpdateTrainingJob(context.Background(), job)
		if updateErr == nil {
			s.auditVoice(context.Background(), meta, VoiceAuditEvent{
				ProfileID: failed.ProfileID,
				Action:    "voice.training.update",
				Decision:  "deny",
				ErrorCode: failed.ErrorCode,
				Metadata: map[string]any{
					"training_job_id": failed.ID,
					"status":          failed.Status,
				},
			})
		}
		return job, err
	}
	go s.watchVoiceTraining(meta, job)
	return job, nil
}

func (s *Service) failTrainingStart(
	meta Meta, job TrainingJob, startErr error,
) (TrainingJob, error) {
	now := timeNowUTC()
	job.Status = TrainingFailed
	job.ErrorCode = CodeVoiceEngineUnavailable
	job.Error = startErr.Error()
	job.FinishedAt = &now
	job.UpdatedAt = now
	failed, updateErr := s.voices.UpdateTrainingJob(context.Background(), job)
	if updateErr == nil {
		s.auditVoice(context.Background(), meta, VoiceAuditEvent{
			ProfileID: failed.ProfileID,
			Action:    "voice.training.update",
			Decision:  "deny",
			ErrorCode: failed.ErrorCode,
			Metadata: map[string]any{
				"training_job_id": failed.ID,
				"status":          failed.Status,
			},
		})
	}
	return job, startErr
}

func (s *Service) watchVoiceTraining(meta Meta, job TrainingJob) {
	ctx, cancel := context.WithTimeout(context.Background(), 24*time.Hour)
	defer cancel()
	ticker := time.NewTicker(2 * time.Second)
	defer ticker.Stop()
	failures := 0
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
		status, err := s.trainer.Status(ctx, job.ID)
		if err != nil {
			failures++
			if failures >= 5 {
				s.finishRemoteTraining(job, RemoteTrainingStatus{
					Status: TrainingFailed, ErrorCode: CodeVoiceEngineUnavailable,
					Error: err.Error(),
				})
				return
			}
			continue
		}
		failures = 0
		if status.ArtifactReady && status.Status == TrainingSucceeded {
			reader, size, artifactErr := s.trainer.Artifact(ctx, job.ID)
			if artifactErr != nil {
				status.Status = TrainingFailed
				status.ErrorCode = CodeVoiceEngineUnavailable
				status.Error = artifactErr.Error()
			} else {
				artifactFile, validatedSize, validationErr := validateVoiceArtifact(
					reader, size, stringValue(status.Metrics["artifact_sha256"]),
				)
				reader.Close()
				if validationErr != nil {
					status.Status = TrainingFailed
					status.ErrorCode = CodeVoiceEngineRejected
					status.Error = validationErr.Error()
				} else {
					saved, createErr := asset.CreateArtifact(
						ctx, s.assets, s.objects, asset.Asset{
							ID: uuid.NewString(), TenantID: job.TenantID,
							OwnerID: job.CreatedBy, Kind: asset.KindVoiceModelArtifact,
							FileName:    "voice-training-" + job.ID + ".zip",
							ContentType: "application/zip",
						}, artifactFile, validatedSize,
					)
					artifactFile.Close()
					_ = os.Remove(artifactFile.Name())
					if createErr != nil {
						status.Status = TrainingFailed
						status.ErrorCode = CodeVoiceEngineUnavailable
						status.Error = "training artifact could not be stored"
					} else {
						if status.Metrics == nil {
							status.Metrics = map[string]any{}
						}
						status.Metrics["artifact_asset_id"] = saved.ID
						status.Metrics["artifact_sha256"] = saved.SHA256
					}
				}
			}
		}
		if status.Status == TrainingSucceeded || status.Status == TrainingFailed ||
			status.Status == TrainingCancelled {
			s.finishRemoteTraining(job, status)
			return
		}
		job.Status = status.Status
		job.Progress = status.Progress
		job.Metrics = status.Metrics
		now := timeNowUTC()
		if job.Status == TrainingRunning && job.StartedAt == nil {
			job.StartedAt = &now
		}
		job.UpdatedAt = now
		if _, err := s.voices.UpdateTrainingJob(ctx, job); err == nil {
			s.auditVoice(ctx, meta, VoiceAuditEvent{
				ProfileID: job.ProfileID,
				Action:    "voice.training.update",
				Decision:  "allow",
				Metadata: map[string]any{
					"training_job_id": job.ID,
					"status":          job.Status,
					"progress":        job.Progress,
				},
			})
		}
	}
}

func validateVoiceArtifact(
	reader io.Reader, size int64, expectedSHA256 string,
) (*os.File, int64, error) {
	if size <= 0 || size > asset.MaxVoiceModelBytes {
		return nil, 0, VoiceProfileError(
			CodeVoiceEngineRejected, "training artifact size is invalid",
		)
	}
	file, err := os.CreateTemp("", "ascent-training-artifact-*.zip")
	if err != nil {
		return nil, 0, Unavailable("training artifact could not be staged")
	}
	cleanup := func() {
		file.Close()
		_ = os.Remove(file.Name())
	}
	hash := sha256.New()
	written, err := io.Copy(
		io.MultiWriter(file, hash), io.LimitReader(reader, size+1),
	)
	if err != nil || written != size {
		cleanup()
		return nil, 0, VoiceProfileError(
			CodeVoiceEngineRejected, "training artifact download was incomplete",
		)
	}
	actualSHA256 := hex.EncodeToString(hash.Sum(nil))
	if expectedSHA256 != "" && !strings.EqualFold(expectedSHA256, actualSHA256) {
		cleanup()
		return nil, 0, VoiceProfileError(
			CodeVoiceEngineRejected, "training artifact SHA-256 does not match the worker",
		)
	}
	archive, err := zip.NewReader(file, size)
	if err != nil {
		cleanup()
		return nil, 0, VoiceProfileError(
			CodeVoiceEngineRejected, "training artifact is not a valid ZIP bundle",
		)
	}
	required := map[string]bool{
		"artifact_manifest.json":              false,
		"checkpoint/lora_config.json":         false,
		"checkpoint/lora_weights.safetensors": false,
		"metrics.json":                        false,
		"provenance.json":                     false,
	}
	for _, member := range archive.File {
		if _, ok := required[member.Name]; ok && member.UncompressedSize64 > 0 {
			required[member.Name] = true
		}
	}
	for name, present := range required {
		if !present {
			cleanup()
			return nil, 0, VoiceProfileError(
				CodeVoiceEngineRejected,
				fmt.Sprintf("training artifact is missing required member %s", name),
			)
		}
	}
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		cleanup()
		return nil, 0, Unavailable("training artifact could not be rewound")
	}
	return file, size, nil
}

func (s *Service) finishRemoteTraining(job TrainingJob, status RemoteTrainingStatus) {
	now := timeNowUTC()
	job.Status = status.Status
	job.Progress = status.Progress
	job.ErrorCode = status.ErrorCode
	job.Error = status.Error
	job.Metrics = status.Metrics
	job.UpdatedAt = now
	job.FinishedAt = &now
	if job.Status == TrainingSucceeded {
		job.Progress = 100
	}
	if job.StartedAt == nil {
		job.StartedAt = job.FinishedAt
	}
	if _, err := s.voices.UpdateTrainingJob(context.Background(), job); err != nil {
		if s.logger != nil {
			s.logger.Warn("persist remote training state failed", "job_id", job.ID, "error", err)
		}
	}
}

var _ VoiceTrainer = (*HTTPVoiceTrainer)(nil)
var _ VoiceTrainingCanceller = (*HTTPVoiceTrainer)(nil)
