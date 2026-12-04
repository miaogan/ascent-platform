package speech

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"strings"
	"time"
)

const maxProviderResponseBytes = 50 << 20

// OpenAIProvider speaks the OpenAI-compatible ASR/TTS wire protocol. Any
// compatible local GPU model server can sit behind it without changing the
// platform contract.
type OpenAIProvider struct {
	asrBaseURL string
	asrAPIKey  string
	ttsBaseURL string
	ttsAPIKey  string
	asrModel   string
	ttsModel   string
	client     *http.Client
}

type OpenAIConfig struct {
	ASRBaseURL string
	ASRAPIKey  string
	TTSBaseURL string
	TTSAPIKey  string
	ASRModel   string
	TTSModel   string
	Timeout    time.Duration
}

func NewOpenAIProvider(cfg OpenAIConfig) *OpenAIProvider {
	timeout := cfg.Timeout
	if timeout <= 0 {
		timeout = 120 * time.Second
	}
	return &OpenAIProvider{
		asrBaseURL: strings.TrimRight(strings.TrimSpace(cfg.ASRBaseURL), "/"),
		asrAPIKey:  strings.TrimSpace(cfg.ASRAPIKey),
		ttsBaseURL: strings.TrimRight(strings.TrimSpace(cfg.TTSBaseURL), "/"),
		ttsAPIKey:  strings.TrimSpace(cfg.TTSAPIKey),
		asrModel:   strings.TrimSpace(cfg.ASRModel),
		ttsModel:   strings.TrimSpace(cfg.TTSModel),
		client:     &http.Client{Timeout: timeout},
	}
}

func (p *OpenAIProvider) Name() string     { return "openai-compatible" }
func (p *OpenAIProvider) ASRModel() string { return p.asrModel }
func (p *OpenAIProvider) TTSModel() string { return p.ttsModel }
func (p *OpenAIProvider) ASRReady() bool   { return p.asrBaseURL != "" && p.asrModel != "" }
func (p *OpenAIProvider) TTSReady() bool   { return p.ttsBaseURL != "" && p.ttsModel != "" }

func (p *OpenAIProvider) Transcribe(
	ctx context.Context, in TranscribeInput,
) (Transcription, error) {
	if !p.ASRReady() {
		return Transcription{}, Unavailable("ASR provider is not configured")
	}
	var body bytes.Buffer
	form := multipart.NewWriter(&body)
	part, err := form.CreateFormFile("file", in.FileName)
	if err != nil {
		return Transcription{}, Unavailable("speech provider request could not be created")
	}
	if _, err := part.Write(in.Data); err != nil {
		return Transcription{}, Unavailable("speech provider request could not be created")
	}
	_ = form.WriteField("model", p.asrModel)
	_ = form.WriteField("response_format", "verbose_json")
	if in.Language != "" {
		_ = form.WriteField("language", in.Language)
	}
	if in.Prompt != "" {
		_ = form.WriteField("prompt", in.Prompt)
	}
	if err := form.Close(); err != nil {
		return Transcription{}, Unavailable("speech provider request could not be created")
	}

	req, err := http.NewRequestWithContext(
		ctx, http.MethodPost, p.asrBaseURL+"/audio/transcriptions", &body,
	)
	if err != nil {
		return Transcription{}, Unavailable("speech provider request could not be created")
	}
	req.Header.Set("Content-Type", form.FormDataContentType())
	setProviderHeaders(req, in.Meta, p.asrAPIKey)
	resp, err := p.client.Do(req)
	if err != nil {
		return Transcription{}, Unavailable("speech provider request failed")
	}
	defer resp.Body.Close()
	raw, readErr := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if readErr != nil {
		return Transcription{}, Unavailable("speech provider response could not be read")
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return Transcription{}, providerStatusError(resp.StatusCode)
	}
	var decoded struct {
		Text         string  `json:"text"`
		Language     string  `json:"language"`
		Duration     float64 `json:"duration"`
		Device       string  `json:"device"`
		ProcessingMS int64   `json:"processing_ms"`
	}
	if err := json.Unmarshal(raw, &decoded); err != nil {
		return Transcription{}, Unavailable("speech provider returned an invalid response")
	}
	if strings.TrimSpace(decoded.Text) == "" {
		return Transcription{}, Unavailable("speech provider returned an empty transcript")
	}
	language := strings.TrimSpace(decoded.Language)
	if language == "" {
		language = strings.TrimSpace(in.Language)
	}
	return Transcription{
		Text: decoded.Text, Language: language, AudioSeconds: decoded.Duration,
		Device: strings.TrimSpace(decoded.Device), ProcessingMS: decoded.ProcessingMS,
	}, nil
}

func (p *OpenAIProvider) Synthesize(
	ctx context.Context, in SynthesisInput,
) (Synthesis, error) {
	if !p.TTSReady() {
		return Synthesis{}, Unavailable("TTS provider is not configured")
	}
	payload := map[string]any{
		"model": p.ttsModel,
		"input": in.Text,
	}
	if in.Voice != "" {
		payload["voice"] = in.Voice
	}
	if in.Format != "" {
		payload["response_format"] = in.Format
	}
	if in.Speed > 0 {
		payload["speed"] = in.Speed
	}
	rawBody, err := json.Marshal(payload)
	if err != nil {
		return Synthesis{}, Unavailable("speech provider request could not be created")
	}
	req, err := http.NewRequestWithContext(
		ctx, http.MethodPost, p.ttsBaseURL+"/audio/speech", bytes.NewReader(rawBody),
	)
	if err != nil {
		return Synthesis{}, Unavailable("speech provider request could not be created")
	}
	req.Header.Set("Content-Type", "application/json")
	setProviderHeaders(req, in.Meta, p.ttsAPIKey)
	resp, err := p.client.Do(req)
	if err != nil {
		return Synthesis{}, Unavailable("speech provider request failed")
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 64<<10))
		return Synthesis{}, providerStatusError(resp.StatusCode)
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, maxProviderResponseBytes+1))
	if err != nil {
		return Synthesis{}, Unavailable("speech provider response could not be read")
	}
	if len(data) == 0 || len(data) > maxProviderResponseBytes {
		return Synthesis{}, Unavailable("speech provider returned an invalid audio payload")
	}
	contentType := strings.ToLower(strings.TrimSpace(strings.Split(resp.Header.Get("Content-Type"), ";")[0]))
	if !strings.HasPrefix(contentType, "audio/") && contentType != "application/octet-stream" {
		return Synthesis{}, Unavailable("speech provider returned a non-audio response")
	}
	if contentType == "application/octet-stream" {
		contentType = formatContentType(in.Format)
	}
	return Synthesis{
		Data: data, ContentType: contentType,
		Device: strings.TrimSpace(resp.Header.Get("X-Speech-Device")),
	}, nil
}

func setProviderHeaders(req *http.Request, meta Meta, apiKey string) {
	if apiKey != "" {
		req.Header.Set("Authorization", "Bearer "+apiKey)
	}
	if meta.TenantID != "" {
		req.Header.Set("x-tenant-id", meta.TenantID)
	}
	if meta.UserID != "" {
		req.Header.Set("x-user-id", meta.UserID)
	}
	if meta.TraceID != "" {
		req.Header.Set("x-trace-id", meta.TraceID)
	}
	if meta.RequestID != "" {
		req.Header.Set("x-request-id", meta.RequestID)
	}
}

func providerStatusError(status int) error {
	switch status {
	case http.StatusBadRequest, http.StatusRequestEntityTooLarge,
		http.StatusUnsupportedMediaType, http.StatusUnprocessableEntity:
		return APIError(CodeInvalidRequest, "speech provider rejected the audio or text input", false, http.StatusBadRequest)
	default:
		return Unavailable(fmt.Sprintf("speech provider returned HTTP %d", status))
	}
}

func formatContentType(format string) string {
	switch strings.ToLower(strings.TrimSpace(format)) {
	case "mp3":
		return "audio/mpeg"
	case "wav", "":
		return "audio/wav"
	case "m4a", "mp4":
		return "audio/mp4"
	case "ogg", "opus":
		return "audio/ogg"
	case "flac":
		return "audio/flac"
	case "webm":
		return "audio/webm"
	default:
		return "application/octet-stream"
	}
}
