package speech

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/nexusflow/nexusflow/backend/internal/asset"
)

type RemoteTrainingStatus struct {
	Status        string         `json:"status"`
	Progress      int            `json:"progress"`
	ErrorCode     string         `json:"error_code,omitempty"`
	Error         string         `json:"error,omitempty"`
	Metrics       map[string]any `json:"metrics,omitempty"`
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

func (t *HTTPVoiceTrainer) Start(ctx context.Context, job TrainingJob) error {
	if t == nil || t.baseURL == "" {
		return VoiceProfileError(
			CodeVoiceEngineUnavailable, "voice training dispatcher is not configured",
		)
	}
	raw, _ := json.Marshal(map[string]any{
		"job_id": job.ID, "tenant_id": job.TenantID, "profile_id": job.ProfileID,
		"engine": job.Engine, "executor": job.Executor, "config": job.Config,
	})
	req, err := http.NewRequestWithContext(
		ctx, http.MethodPost, t.baseURL+"/v1/training-jobs", bytes.NewReader(raw),
	)
	if err != nil {
		return Invalid("voice training request is invalid")
	}
	req.Header.Set("Content-Type", "application/json")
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
		return job, nil
	}
	startCtx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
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
				saved, createErr := asset.CreateArtifact(
					ctx, s.assets, s.objects, asset.Asset{
						ID: uuid.NewString(), TenantID: job.TenantID,
						OwnerID: job.CreatedBy, Kind: asset.KindVoiceModelArtifact,
						FileName:    "voice-training-" + job.ID + ".zip",
						ContentType: "application/zip",
					}, reader, size,
				)
				reader.Close()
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
