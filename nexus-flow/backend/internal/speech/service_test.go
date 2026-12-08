package speech

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
	"github.com/nexusflow/nexusflow/backend/internal/platform/log"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

type fakeProvider struct {
	transcript Transcription
	audio      []byte
	err        error
}

type denyQuota struct{}

func (denyQuota) Allow(context.Context, string) (bool, error) { return false, nil }
func (denyQuota) Close() error                                { return nil }

func (p *fakeProvider) Name() string     { return "fake-provider" }
func (p *fakeProvider) ASRModel() string { return "fake-asr" }
func (p *fakeProvider) TTSModel() string { return "fake-tts" }
func (p *fakeProvider) ASRReady() bool   { return true }
func (p *fakeProvider) TTSReady() bool   { return true }
func (p *fakeProvider) Transcribe(context.Context, TranscribeInput) (Transcription, error) {
	return p.transcript, p.err
}
func (p *fakeProvider) Synthesize(context.Context, SynthesisInput) (Synthesis, error) {
	if p.err != nil {
		return Synthesis{}, p.err
	}
	return Synthesis{Data: p.audio, ContentType: "audio/wav"}, nil
}

func newSpeechTestService(t *testing.T, provider Provider) (*Service, asset.Store, *capability.MemoryStore) {
	t.Helper()
	objects, err := store.NewLocalObjectStore(t.TempDir(), "memory://objects")
	if err != nil {
		t.Fatalf("object store: %v", err)
	}
	assets := asset.NewMemoryStore()
	calls := capability.NewMemoryStore(90)
	service := NewService(assets, objects, provider, calls, log.New("speech-test"), ServiceConfig{
		ServiceToken: "service-token", RequestTimeout: time.Second,
		MaxConcurrency: 2, MaxPending: 2,
	})
	return service, assets, calls
}

func speechRequest(t *testing.T, service *Service, path, body string) *httptest.ResponseRecorder {
	t.Helper()
	req := httptest.NewRequest(http.MethodPost, path, bytes.NewBufferString(body))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer service-token")
	req.Header.Set("x-tenant-id", "t1")
	req.Header.Set("x-user-id", "u1")
	req.Header.Set("x-trace-id", "trace-1")
	rec := httptest.NewRecorder()
	service.Handler().ServeHTTP(rec, req)
	return rec
}

func TestSpeechServiceTranscribesAssetAndRecordsBilling(t *testing.T) {
	provider := &fakeProvider{transcript: Transcription{Text: "hello", Language: "en", AudioSeconds: 1.5}}
	service, assets, calls := newSpeechTestService(t, provider)
	input, err := asset.CreateAudio(context.Background(), assets, objectStoreFromService(t, service), asset.Asset{
		TenantID: "t1", OwnerID: "u1", Kind: asset.KindAudioInput,
		FileName: "voice.wav", ContentType: "audio/wav",
	}, []byte("RIFF\x00\x00\x00\x00WAVEaudio"))
	if err != nil {
		t.Fatalf("create input: %v", err)
	}

	rec := speechRequest(t, service, "/v1/asr", `{"asset_id":"`+input.ID+`","language":"en"}`)
	if rec.Code != http.StatusOK {
		t.Fatalf("asr = %d %s", rec.Code, rec.Body.String())
	}
	var out ASRResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		t.Fatalf("decode asr: %v", err)
	}
	if out.Text != "hello" || out.AssetID != input.ID || out.BillableUnits != 1500 {
		t.Fatalf("asr output = %+v", out)
	}
	records, _ := calls.Calls(context.Background(), capability.Filter{TenantID: "t1", Capability: capability.CapabilityASR})
	if len(records) != 1 || records[0].BillableUnits != 1500 || records[0].TraceID != "trace-1" {
		t.Fatalf("capability records = %+v", records)
	}
}

func TestSpeechServiceSynthesizesAsset(t *testing.T) {
	provider := &fakeProvider{audio: []byte("RIFF\x00\x00\x00\x00WAVEtts")}
	service, assets, calls := newSpeechTestService(t, provider)
	rec := speechRequest(t, service, "/v1/tts", `{"text":"hello","format":"wav","voice":"voice-1"}`)
	if rec.Code != http.StatusOK {
		t.Fatalf("tts = %d %s", rec.Code, rec.Body.String())
	}
	var out TTSResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		t.Fatalf("decode tts: %v", err)
	}
	if out.AssetID == "" || out.ContentType != "audio/wav" || out.BillableUnits != 5 {
		t.Fatalf("tts output = %+v", out)
	}
	if _, err := assets.Get(context.Background(), "t1", out.AssetID); err != nil {
		t.Fatalf("stored asset: %v", err)
	}
	records, _ := calls.Calls(context.Background(), capability.Filter{TenantID: "t1", Capability: capability.CapabilityTTS})
	if len(records) != 1 || records[0].BillingUnit != BillingUnitCharacter {
		t.Fatalf("capability records = %+v", records)
	}
}

func TestSpeechServiceFailsClosedWhenProviderIsUnavailable(t *testing.T) {
	provider := &fakeProvider{err: Unavailable("model worker unavailable")}
	service, assets, _ := newSpeechTestService(t, provider)
	input, err := asset.CreateAudio(context.Background(), assets, objectStoreFromService(t, service), asset.Asset{
		TenantID: "t1", OwnerID: "u1", Kind: asset.KindAudioInput,
		FileName: "voice.wav", ContentType: "audio/wav",
	}, []byte("RIFF\x00\x00\x00\x00WAVEaudio"))
	if err != nil {
		t.Fatalf("create input: %v", err)
	}
	rec := speechRequest(t, service, "/v1/asr", `{"asset_id":"`+input.ID+`"}`)
	if rec.Code != http.StatusServiceUnavailable || !bytes.Contains(rec.Body.Bytes(), []byte(CodeCapabilityUnavailable)) {
		t.Fatalf("asr = %d %s", rec.Code, rec.Body.String())
	}
}

func TestSpeechServiceReportsCapabilityReadinessSeparately(t *testing.T) {
	provider := &fakeProvider{
		transcript: Transcription{Text: "hello", AudioSeconds: 1},
		audio:      []byte("RIFF\x00\x00\x00\x00WAVEtts"),
	}
	service, _, _ := newSpeechTestService(t, provider)
	service.provider = &partialProvider{fakeProvider: provider, asrReady: false}

	health := httptest.NewRecorder()
	service.Handler().ServeHTTP(health, httptest.NewRequest(http.MethodGet, "/healthz", nil))
	if health.Code != http.StatusOK ||
		!bytes.Contains(health.Body.Bytes(), []byte(`"asr_ready":false`)) ||
		!bytes.Contains(health.Body.Bytes(), []byte(`"tts_ready":true`)) {
		t.Fatalf("health = %d %s", health.Code, health.Body.String())
	}

	rec := speechRequest(t, service, "/v1/asr", `{"asset_id":"missing"}`)
	if rec.Code != http.StatusServiceUnavailable ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeCapabilityUnavailable)) {
		t.Fatalf("unconfigured ASR = %d %s", rec.Code, rec.Body.String())
	}

	rec = speechRequest(t, service, "/v1/tts", `{"text":"hello","format":"wav"}`)
	if rec.Code != http.StatusOK {
		t.Fatalf("configured TTS = %d %s", rec.Code, rec.Body.String())
	}
}

type partialProvider struct {
	*fakeProvider
	asrReady bool
}

func (p *partialProvider) ASRReady() bool { return p.asrReady }

func TestSpeechServiceRequiresBillableASRDuration(t *testing.T) {
	provider := &fakeProvider{transcript: Transcription{Text: "hello"}}
	service, assets, _ := newSpeechTestService(t, provider)
	input, err := asset.CreateAudio(context.Background(), assets, objectStoreFromService(t, service), asset.Asset{
		TenantID: "t1", OwnerID: "u1", Kind: asset.KindAudioInput,
		FileName: "voice.wav", ContentType: "audio/wav",
	}, []byte("RIFF\x00\x00\x00\x00WAVEaudio"))
	if err != nil {
		t.Fatalf("create input: %v", err)
	}
	rec := speechRequest(t, service, "/v1/asr", `{"asset_id":"`+input.ID+`"}`)
	if rec.Code != http.StatusServiceUnavailable ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeCapabilityUnavailable)) {
		t.Fatalf("asr without duration = %d %s", rec.Code, rec.Body.String())
	}
}

func TestSpeechServiceFailsClosedWhenTenantQuotaIsExhausted(t *testing.T) {
	provider := &fakeProvider{transcript: Transcription{Text: "hello", AudioSeconds: 1}}
	service, _, calls := newSpeechTestService(t, provider)
	service.quota = denyQuota{}
	rec := speechRequest(t, service, "/v1/asr", `{"asset_id":"asset-input"}`)
	if rec.Code != http.StatusTooManyRequests ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeQuotaExceeded)) {
		t.Fatalf("asr quota = %d %s", rec.Code, rec.Body.String())
	}
	records, _ := calls.Calls(context.Background(), capability.Filter{
		TenantID: "t1", Capability: capability.CapabilityASR,
	})
	if len(records) != 1 || records[0].ErrorCode != CodeQuotaExceeded {
		t.Fatalf("quota audit = %+v", records)
	}
}

func objectStoreFromService(t *testing.T, service *Service) store.ObjectStore {
	t.Helper()
	// Tests only use this helper after constructing the service, whose object
	// store is private to the package.
	return service.objects
}
