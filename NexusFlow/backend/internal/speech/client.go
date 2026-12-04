package speech

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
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
	if c.baseURL == "" || c.token == "" {
		return Unavailable("speech service target or token is not configured")
	}
	body, err := json.Marshal(input)
	if err != nil {
		return fmt.Errorf("speech client: encode request: %w", err)
	}
	req, err := http.NewRequestWithContext(
		ctx, http.MethodPost, c.baseURL+path, bytes.NewReader(body),
	)
	if err != nil {
		return fmt.Errorf("speech client: build request: %w", err)
	}
	req.Header.Set("Content-Type", "application/json")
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
	if err := json.Unmarshal(raw, output); err != nil {
		return Unavailable("speech service returned an invalid response")
	}
	return nil
}

func (c *Client) Ready() bool { return c.baseURL != "" && c.token != "" }
