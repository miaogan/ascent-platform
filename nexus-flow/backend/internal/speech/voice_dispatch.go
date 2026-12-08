package speech

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

// VoiceEngineEndpoint is one isolated model runtime. Keeping a separate URL
// per engine lets VoxCPM2, CosyVoice and RVC run in different Python/torch
// environments without introducing a second control plane.
type VoiceEngineEndpoint struct {
	URL   string
	Token string
}

type VoiceDispatcherConfig struct {
	Endpoints map[string]VoiceEngineEndpoint
	Timeout   time.Duration
}

// VoiceDispatcher resolves a published model version's engine to its runtime
// and streams the tenant-owned reference/artifact objects to that worker. The
// worker never receives a host path or chooses a model by UUID.
type VoiceDispatcher struct {
	assets    asset.Store
	objects   store.ObjectStore
	endpoints map[string]VoiceEngineEndpoint
	client    *http.Client
}

func NewVoiceDispatcher(
	assets asset.Store, objects store.ObjectStore, cfg VoiceDispatcherConfig,
) *VoiceDispatcher {
	timeout := cfg.Timeout
	if timeout <= 0 {
		timeout = 5 * time.Minute
	}
	endpoints := make(map[string]VoiceEngineEndpoint, len(cfg.Endpoints))
	for engine, endpoint := range cfg.Endpoints {
		endpoint.URL = strings.TrimRight(strings.TrimSpace(endpoint.URL), "/")
		endpoint.Token = strings.TrimSpace(endpoint.Token)
		if endpoint.URL != "" {
			endpoints[strings.ToLower(strings.TrimSpace(engine))] = endpoint
		}
	}
	return &VoiceDispatcher{
		assets: assets, objects: objects, endpoints: endpoints,
		client: &http.Client{Timeout: timeout},
	}
}

func (d *VoiceDispatcher) Configured(engine string) bool {
	if d == nil {
		return false
	}
	_, ok := d.endpoints[strings.ToLower(strings.TrimSpace(engine))]
	return ok
}

func (d *VoiceDispatcher) AnyConfigured() bool {
	return d != nil && len(d.endpoints) > 0
}

func (d *VoiceDispatcher) Synthesize(
	ctx context.Context, in SynthesisInput,
) (Synthesis, error) {
	if d == nil {
		return Synthesis{}, VoiceProfileError(
			CodeVoiceEngineUnavailable, "shared voice dispatcher is not configured",
		)
	}
	engine := strings.ToLower(strings.TrimSpace(in.VoiceEngine))
	endpoint, ok := d.endpoints[engine]
	if !ok {
		return Synthesis{}, VoiceProfileError(
			CodeVoiceEngineUnavailable,
			fmt.Sprintf("voice engine %q is not available", engine),
		)
	}
	reference, err := d.assets.Get(ctx, in.Meta.TenantID, in.ReferenceAssetID)
	if err != nil {
		return Synthesis{}, VoiceProfileError(
			CodeVoiceInvalidReference, "reference asset is unavailable",
		)
	}
	var artifact asset.Asset
	if in.ArtifactAssetID != "" {
		artifact, err = d.assets.Get(ctx, in.Meta.TenantID, in.ArtifactAssetID)
		if err != nil {
			return Synthesis{}, VoiceProfileError(
				CodeVoiceArtifactNotFound, "model artifact is unavailable",
			)
		}
	}

	body, contentType, size, cleanup, err := d.synthesisBody(ctx, in, reference, artifact)
	if err != nil {
		return Synthesis{}, Unavailable("shared voice worker input could not be prepared")
	}
	defer cleanup()
	target := endpoint.URL
	if !strings.HasSuffix(target, "/v1/synthesize") {
		target += "/v1/synthesize"
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, target, body)
	if err != nil {
		return Synthesis{}, Unavailable("shared voice worker request is invalid")
	}
	req.Header.Set("Content-Type", contentType)
	req.ContentLength = size
	req.Header.Set("x-trace-id", in.Meta.TraceID)
	req.Header.Set("x-request-id", in.Meta.RequestID)
	if endpoint.Token != "" {
		req.Header.Set("Authorization", "Bearer "+endpoint.Token)
	}
	resp, err := d.client.Do(req)
	if err != nil {
		return Synthesis{}, VoiceProfileError(
			CodeVoiceEngineUnavailable,
			fmt.Sprintf("%s inference worker is unavailable", engine),
		)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return Synthesis{}, decodeEngineError(resp, engine)
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, asset.MaxAudioBytes+1))
	if err != nil {
		return Synthesis{}, VoiceProfileError(
			CodeVoiceEngineRejected, "voice engine response could not be read",
		)
	}
	if len(raw) == 0 || len(raw) > asset.MaxAudioBytes {
		return Synthesis{}, VoiceProfileError(
			CodeVoiceEngineRejected, "voice engine returned an invalid audio body",
		)
	}
	audioType, ok := asset.SniffAudio(raw[:min(len(raw), 16)], resp.Header.Get("Content-Type"))
	if !ok {
		return Synthesis{}, VoiceProfileError(
			CodeVoiceEngineRejected, "voice engine did not return supported audio",
		)
	}
	device := strings.TrimSpace(resp.Header.Get("x-voice-device"))
	return Synthesis{Data: raw, ContentType: audioType, Device: device}, nil
}

type engineSynthesisMetadata struct {
	Text                string  `json:"text"`
	Format              string  `json:"format"`
	Speed               float64 `json:"speed,omitempty"`
	Engine              string  `json:"engine"`
	VoiceProfileID      string  `json:"voice_profile_id"`
	VoiceModelVersionID string  `json:"voice_model_version_id"`
	VoiceModelVersion   int     `json:"voice_model_version"`
	ReferenceAssetID    string  `json:"reference_asset_id"`
	ArtifactAssetID     string  `json:"artifact_asset_id,omitempty"`
	ProductID           string  `json:"product_id"`
	AccountID           string  `json:"account_id,omitempty"`
	PersonaID           string  `json:"persona_id,omitempty"`
	ProjectID           string  `json:"project_id,omitempty"`
	Operation           string  `json:"operation"`
	TraceID             string  `json:"trace_id"`
	TenantID            string  `json:"tenant_id"`
}

func (d *VoiceDispatcher) synthesisBody(
	ctx context.Context, in SynthesisInput, reference, artifact asset.Asset,
) (*os.File, string, int64, func(), error) {
	file, err := os.CreateTemp("", "ascent-voice-request-*.multipart")
	if err != nil {
		return nil, "", 0, func() {}, err
	}
	cleanup := func() {
		file.Close()
		_ = os.Remove(file.Name())
	}
	form := multipart.NewWriter(file)
	raw, err := json.Marshal(engineSynthesisMetadata{
		Text: in.Text, Format: in.Format, Speed: in.Speed, Engine: in.VoiceEngine,
		VoiceProfileID: in.VoiceProfileID, VoiceModelVersionID: in.VoiceModelVersionID,
		VoiceModelVersion: in.VoiceModelVersion, ReferenceAssetID: in.ReferenceAssetID,
		ArtifactAssetID: in.ArtifactAssetID, ProductID: in.ProductID,
		AccountID: in.Scope.AccountID, PersonaID: in.Scope.PersonaID,
		ProjectID: in.Scope.ProjectID, Operation: in.Operation,
		TraceID: in.Meta.TraceID, TenantID: in.Meta.TenantID,
	})
	if err != nil {
		cleanup()
		return nil, "", 0, func() {}, err
	}
	if err := form.WriteField("metadata", string(raw)); err != nil {
		cleanup()
		return nil, "", 0, func() {}, err
	}
	if err := writeAssetPart(ctx, form, "reference", reference, d.objects); err != nil {
		cleanup()
		return nil, "", 0, func() {}, err
	}
	if artifact.ID != "" {
		if err := writeAssetPart(ctx, form, "artifact", artifact, d.objects); err != nil {
			cleanup()
			return nil, "", 0, func() {}, err
		}
	}
	contentType := form.FormDataContentType()
	if err := form.Close(); err != nil {
		cleanup()
		return nil, "", 0, func() {}, err
	}
	info, err := file.Stat()
	if err != nil {
		cleanup()
		return nil, "", 0, func() {}, err
	}
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		cleanup()
		return nil, "", 0, func() {}, err
	}
	return file, contentType, info.Size(), cleanup, nil
}

func writeAssetPart(
	ctx context.Context, form *multipart.Writer, field string, a asset.Asset,
	objects store.ObjectStore,
) error {
	reader, err := objects.Get(ctx, a.ObjectKey)
	if err != nil {
		return err
	}
	defer reader.Close()
	part, err := form.CreateFormFile(field, a.FileName)
	if err != nil {
		return err
	}
	_, err = io.Copy(part, reader)
	return err
}

func decodeEngineError(resp *http.Response, engine string) error {
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	var envelope struct {
		Error struct {
			Code    string `json:"code"`
			Message string `json:"message"`
		} `json:"error"`
	}
	if json.Unmarshal(raw, &envelope) == nil && envelope.Error.Message != "" {
		code := strings.TrimSpace(envelope.Error.Code)
		if code == "" {
			code = CodeVoiceEngineRejected
		}
		if resp.StatusCode == http.StatusServiceUnavailable {
			code = CodeVoiceEngineUnavailable
		}
		return VoiceProfileError(code, engine+": "+envelope.Error.Message)
	}
	message := strings.TrimSpace(string(bytes.TrimSpace(raw)))
	if len(message) > 500 {
		message = message[:500]
	}
	if message == "" {
		message = http.StatusText(resp.StatusCode)
	}
	return VoiceProfileError(CodeVoiceEngineRejected, engine+": "+message)
}

// RoutedProvider keeps the generic OpenAI-compatible TTS/ASR compatibility
// path, but switches to the shared voice dispatcher whenever the resolver
// selected a stable VoiceModelVersion.
type RoutedProvider struct {
	Legacy Provider
	Voice  *VoiceDispatcher
}

func (p *RoutedProvider) Name() string {
	if p == nil {
		return "none"
	}
	if p.Voice != nil && p.Voice.AnyConfigured() {
		return "shared-voice-dispatcher"
	}
	if p.Legacy != nil {
		return p.Legacy.Name()
	}
	return "none"
}

func (p *RoutedProvider) ASRModel() string {
	if p == nil || p.Legacy == nil {
		return ""
	}
	return p.Legacy.ASRModel()
}

func (p *RoutedProvider) TTSModel() string {
	if p == nil {
		return ""
	}
	if p.Voice != nil && p.Voice.AnyConfigured() {
		return "shared-voice"
	}
	return p.Legacy.TTSModel()
}

func (p *RoutedProvider) ASRReady() bool {
	return p != nil && p.Legacy != nil && p.Legacy.ASRReady()
}

func (p *RoutedProvider) TTSReady() bool {
	if p == nil {
		return false
	}
	return (p.Voice != nil && p.Voice.AnyConfigured()) ||
		(p.Legacy != nil && p.Legacy.TTSReady())
}

func (p *RoutedProvider) Transcribe(
	ctx context.Context, in TranscribeInput,
) (Transcription, error) {
	if p == nil || p.Legacy == nil {
		return Transcription{}, Unavailable("ASR provider is not configured")
	}
	return p.Legacy.Transcribe(ctx, in)
}

func (p *RoutedProvider) Synthesize(
	ctx context.Context, in SynthesisInput,
) (Synthesis, error) {
	if strings.TrimSpace(in.VoiceEngine) != "" {
		if p == nil || p.Voice == nil {
			return Synthesis{}, VoiceProfileError(
				CodeVoiceEngineUnavailable, "shared voice dispatcher is not configured",
			)
		}
		return p.Voice.Synthesize(ctx, in)
	}
	if p == nil || p.Legacy == nil {
		return Synthesis{}, Unavailable("TTS provider is not configured")
	}
	return p.Legacy.Synthesize(ctx, in)
}

// EngineHealth is exposed by the speech health endpoint so operators can tell
// a configured but unreachable model runtime from a missing configuration.
type EngineHealth struct {
	Configured bool   `json:"configured"`
	Ready      bool   `json:"ready"`
	Reason     string `json:"reason,omitempty"`
	Device     string `json:"device,omitempty"`
}

func (d *VoiceDispatcher) Health(ctx context.Context) map[string]EngineHealth {
	out := make(map[string]EngineHealth, len(voiceEngines))
	var mu sync.Mutex
	var wg sync.WaitGroup
	for engine := range voiceEngines {
		engine := engine
		endpoint := ""
		if d != nil {
			endpoint = d.endpoints[engine].URL
		}
		configured := endpoint != ""
		out[engine] = EngineHealth{Configured: configured}
		if !configured {
			out[engine] = EngineHealth{Configured: false, Reason: "endpoint is not configured"}
			continue
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			health := probeEngine(ctx, d.client, endpoint, d.endpoints[engine].Token)
			mu.Lock()
			out[engine] = health
			mu.Unlock()
		}()
	}
	wg.Wait()
	return out
}

func probeEngine(
	parent context.Context, client *http.Client, endpoint, token string,
) EngineHealth {
	ctx, cancel := context.WithTimeout(parent, 2*time.Second)
	defer cancel()
	target, err := url.JoinPath(endpoint, "healthz")
	if err != nil {
		return EngineHealth{Configured: true, Reason: "invalid endpoint"}
	}
	req, _ := http.NewRequestWithContext(ctx, http.MethodGet, target, nil)
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	resp, err := client.Do(req)
	if err != nil {
		return EngineHealth{Configured: true, Reason: "worker is unreachable"}
	}
	defer resp.Body.Close()
	var payload struct {
		Ready  bool   `json:"ready"`
		Reason string `json:"reason"`
		Device string `json:"device"`
	}
	if resp.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&payload) != nil {
		return EngineHealth{Configured: true, Reason: "worker health response is invalid"}
	}
	return EngineHealth{
		Configured: true, Ready: payload.Ready,
		Reason: strings.TrimSpace(payload.Reason), Device: strings.TrimSpace(payload.Device),
	}
}

func min(a, b int) int {
	if a < b {
		return a
	}
	return b
}

var _ Provider = (*RoutedProvider)(nil)
