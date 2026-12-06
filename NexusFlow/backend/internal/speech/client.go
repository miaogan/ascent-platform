package speech

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

type Client struct {
	baseURL string
	token   string
	client  *http.Client
}

func NewClient(baseURL, token string, timeout time.Duration) *Client {
	if timeout <= 0 {
		timeout = 3 * time.Minute
	}
	return &Client{
		baseURL: strings.TrimRight(strings.TrimSpace(baseURL), "/"),
		token:   strings.TrimSpace(token),
		client:  &http.Client{Timeout: timeout},
	}
}

func (c *Client) Transcribe(
	ctx context.Context, meta Meta, req ASRRequest,
) (ASRResponse, error) {
	var out ASRResponse
	err := c.call(ctx, meta, "/v1/asr", req, &out)
	return out, err
}

func (c *Client) Synthesize(
	ctx context.Context, meta Meta, req TTSRequest,
) (TTSResponse, error) {
	var out TTSResponse
	err := c.call(ctx, meta, "/v1/tts", req, &out)
	return out, err
}

func (c *Client) call(
	ctx context.Context, meta Meta, path string, input, output any,
) error {
	return c.callMethod(ctx, http.MethodPost, meta, path, input, output)
}

func (c *Client) callMethod(
	ctx context.Context, method string, meta Meta, path string, input, output any,
) error {
	if c.baseURL == "" || c.token == "" {
		return Unavailable("speech service target or token is not configured")
	}
	var body []byte
	var err error
	if input != nil {
		body, err = json.Marshal(input)
		if err != nil {
			return fmt.Errorf("speech client: encode request: %w", err)
		}
	}
	req, err := http.NewRequestWithContext(
		ctx, method, c.baseURL+path, bytes.NewReader(body),
	)
	if err != nil {
		return fmt.Errorf("speech client: build request: %w", err)
	}
	if input != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("x-tenant-id", meta.TenantID)
	req.Header.Set("x-user-id", meta.UserID)
	req.Header.Set("x-trace-id", meta.TraceID)
	req.Header.Set("x-request-id", meta.RequestID)
	resp, err := c.client.Do(req)
	if err != nil {
		return Unavailable("speech service request failed")
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return Unavailable("speech service response could not be read")
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		var envelope struct {
			Error *Error `json:"error"`
		}
		if json.Unmarshal(raw, &envelope) == nil && envelope.Error != nil {
			envelope.Error.HTTP = resp.StatusCode
			return envelope.Error
		}
		return Unavailable(fmt.Sprintf("speech service returned HTTP %d", resp.StatusCode))
	}
	if resp.StatusCode == http.StatusNoContent || len(bytes.TrimSpace(raw)) == 0 {
		return nil
	}
	if err := json.Unmarshal(raw, output); err != nil {
		return Unavailable("speech service returned an invalid response")
	}
	return nil
}

func (c *Client) Ready() bool { return c.baseURL != "" && c.token != "" }

func (c *Client) CreateVoiceProfile(
	ctx context.Context, meta Meta, req CreateVoiceProfileRequest,
) (VoiceProfile, error) {
	var out struct {
		Profile VoiceProfile `json:"profile"`
	}
	err := c.call(ctx, meta, "/v1/voices/profiles", req, &out)
	return out.Profile, err
}

func (c *Client) ListVoiceProfiles(ctx context.Context, meta Meta) ([]VoiceProfile, error) {
	var out struct {
		Profiles []VoiceProfile `json:"profiles"`
	}
	err := c.callMethod(ctx, http.MethodGet, meta, "/v1/voices/profiles", nil, &out)
	return out.Profiles, err
}

func (c *Client) VoiceCapabilities(
	ctx context.Context, meta Meta,
) (VoiceCapabilityResponse, error) {
	var out VoiceCapabilityResponse
	err := c.callMethod(ctx, http.MethodGet, meta, "/v1/voices/capabilities", nil, &out)
	return out, err
}

func (c *Client) ListAuthorizedVoices(
	ctx context.Context, meta Meta, productID, accountID, personaID, projectID string,
) ([]AuthorizedVoice, error) {
	params := url.Values{}
	params.Set("product_id", productID)
	if accountID != "" {
		params.Set("account_id", accountID)
	}
	if personaID != "" {
		params.Set("persona_id", personaID)
	}
	if projectID != "" {
		params.Set("project_id", projectID)
	}
	var out struct {
		Voices []AuthorizedVoice `json:"voices"`
	}
	err := c.callMethod(
		ctx, http.MethodGet, meta, "/v1/voices/available?"+params.Encode(), nil, &out,
	)
	return out.Voices, err
}

func (c *Client) GetVoiceProfile(
	ctx context.Context, meta Meta, id string,
) (VoiceProfile, []ProductGrant, []VoiceModelVersion, error) {
	var out struct {
		Profile  VoiceProfile        `json:"profile"`
		Grants   []ProductGrant      `json:"grants"`
		Versions []VoiceModelVersion `json:"versions"`
	}
	err := c.callMethod(ctx, http.MethodGet, meta, "/v1/voices/profiles/"+id, nil, &out)
	return out.Profile, out.Grants, out.Versions, err
}

func (c *Client) CreateVoiceGrant(
	ctx context.Context, meta Meta, profileID string, req CreateVoiceGrantRequest,
) (ProductGrant, error) {
	var out struct {
		Grant ProductGrant `json:"grant"`
	}
	err := c.call(ctx, meta, "/v1/voices/profiles/"+profileID+"/grants", req, &out)
	return out.Grant, err
}

func (c *Client) RevokeVoiceGrant(
	ctx context.Context, meta Meta, profileID, grantID string,
) error {
	return c.callMethod(
		ctx, http.MethodDelete, meta,
		"/v1/voices/profiles/"+profileID+"/grants/"+grantID, nil, &struct{}{},
	)
}

func (c *Client) UpdateVoiceAuthorization(
	ctx context.Context, meta Meta, profileID string, authorization VoiceAuthorization,
) (VoiceProfile, error) {
	var out struct {
		Profile VoiceProfile `json:"profile"`
	}
	err := c.callMethod(
		ctx, http.MethodPut, meta,
		"/v1/voices/profiles/"+profileID+"/authorization", authorization, &out,
	)
	return out.Profile, err
}

func (c *Client) CreateVoiceModelVersion(
	ctx context.Context, meta Meta, profileID string, req CreateVoiceModelRequest,
) (VoiceModelVersion, error) {
	var out struct {
		Version VoiceModelVersion `json:"version"`
	}
	err := c.call(ctx, meta, "/v1/voices/profiles/"+profileID+"/versions", req, &out)
	return out.Version, err
}

func (c *Client) ListVoiceModelVersions(
	ctx context.Context, meta Meta, profileID string,
) ([]VoiceModelVersion, error) {
	var out struct {
		Versions []VoiceModelVersion `json:"versions"`
	}
	err := c.callMethod(
		ctx, http.MethodGet, meta, "/v1/voices/profiles/"+profileID+"/versions", nil, &out,
	)
	return out.Versions, err
}

func (c *Client) PublishVoiceModelVersion(
	ctx context.Context, meta Meta, profileID, versionID string,
) (VoiceModelVersion, error) {
	var out struct {
		Version VoiceModelVersion `json:"version"`
	}
	path := "/v1/voices/profiles/" + profileID + "/versions/" + versionID + "/publish"
	err := c.call(ctx, meta, path, struct{}{}, &out)
	return out.Version, err
}

func (c *Client) RollbackVoiceModelVersion(
	ctx context.Context, meta Meta, profileID, versionID string, req RollbackVoiceRequest,
) (VoiceModelVersion, error) {
	var out struct {
		Version VoiceModelVersion `json:"version"`
	}
	path := "/v1/voices/profiles/" + profileID + "/versions/" + versionID + "/rollback"
	err := c.call(ctx, meta, path, req, &out)
	return out.Version, err
}

func (c *Client) ArchiveVoiceProfile(
	ctx context.Context, meta Meta, profileID string, req ArchiveVoiceRequest,
) (VoiceProfile, VoiceArchiveRecord, error) {
	var out struct {
		Profile VoiceProfile       `json:"profile"`
		Archive VoiceArchiveRecord `json:"archive"`
	}
	err := c.call(ctx, meta, "/v1/voices/profiles/"+profileID+"/archive", req, &out)
	return out.Profile, out.Archive, err
}

func (c *Client) RestoreVoiceProfile(
	ctx context.Context, meta Meta, profileID string,
) (VoiceProfile, error) {
	var out struct {
		Profile VoiceProfile `json:"profile"`
	}
	err := c.call(
		ctx, meta, "/v1/voices/profiles/"+profileID+"/restore", struct{}{}, &out,
	)
	return out.Profile, err
}

func (c *Client) CreateVoiceTrainingJob(
	ctx context.Context, meta Meta, profileID string, req CreateVoiceTrainingJobRequest,
) (TrainingJob, error) {
	var out struct {
		Job TrainingJob `json:"training_job"`
	}
	err := c.call(ctx, meta, "/v1/voices/profiles/"+profileID+"/training-jobs", req, &out)
	return out.Job, err
}

func (c *Client) UpdateVoiceTrainingJob(
	ctx context.Context, meta Meta, jobID string, req UpdateVoiceTrainingJobRequest,
) (TrainingJob, error) {
	var out struct {
		Job TrainingJob `json:"training_job"`
	}
	err := c.callMethod(
		ctx, http.MethodPatch, meta, "/v1/voices/training-jobs/"+jobID, req, &out,
	)
	return out.Job, err
}

func (c *Client) GetVoiceTrainingJob(
	ctx context.Context, meta Meta, jobID string,
) (TrainingJob, error) {
	var out struct {
		Job TrainingJob `json:"training_job"`
	}
	err := c.callMethod(
		ctx, http.MethodGet, meta, "/v1/voices/training-jobs/"+jobID, nil, &out,
	)
	return out.Job, err
}

func (c *Client) ListVoiceTrainingJobs(
	ctx context.Context, meta Meta, profileID string,
) ([]TrainingJob, error) {
	path := "/v1/voices/training-jobs"
	if profileID != "" {
		path += "?profile_id=" + profileID
	}
	var out struct {
		Jobs []TrainingJob `json:"training_jobs"`
	}
	err := c.callMethod(ctx, http.MethodGet, meta, path, nil, &out)
	return out.Jobs, err
}

func (c *Client) GetVoiceTrainingLog(
	ctx context.Context, meta Meta, jobID string,
) (VoiceTrainingLog, error) {
	var out struct {
		Log VoiceTrainingLog `json:"training_log"`
	}
	err := c.callMethod(
		ctx, http.MethodGet, meta, "/v1/voices/training-jobs/"+jobID+"/log", nil, &out,
	)
	return out.Log, err
}

func (c *Client) CancelVoiceTrainingJob(
	ctx context.Context, meta Meta, jobID string,
) (TrainingJob, error) {
	var out struct {
		Job TrainingJob `json:"training_job"`
	}
	err := c.call(
		ctx, meta, "/v1/voices/training-jobs/"+jobID+"/cancel", struct{}{}, &out,
	)
	return out.Job, err
}

func (c *Client) ListVoiceArtifacts(
	ctx context.Context, meta Meta, profileID string,
) ([]VoiceArtifact, error) {
	path := "/v1/voices/artifacts"
	if profileID != "" {
		path += "?profile_id=" + profileID
	}
	var out struct {
		Artifacts []VoiceArtifact `json:"artifacts"`
	}
	err := c.callMethod(ctx, http.MethodGet, meta, path, nil, &out)
	return out.Artifacts, err
}

func (c *Client) ListVoiceAudit(
	ctx context.Context, meta Meta, profileID string, limit int,
) ([]VoiceAuditEvent, error) {
	path := "/v1/voices/audit?limit=" + fmt.Sprint(limit)
	if profileID != "" {
		path += "&profile_id=" + profileID
	}
	var out struct {
		Events []VoiceAuditEvent `json:"events"`
	}
	err := c.callMethod(ctx, http.MethodGet, meta, path, nil, &out)
	return out.Events, err
}
