package speech

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestOpenAIProviderTranscribe(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/audio/transcriptions" {
			t.Errorf("path = %s", r.URL.Path)
		}
		if r.Header.Get("Authorization") != "Bearer key" || r.Header.Get("x-tenant-id") != "t1" {
			t.Errorf("headers = %v", r.Header)
		}
		if err := r.ParseMultipartForm(1 << 20); err != nil {
			t.Fatalf("parse multipart: %v", err)
		}
		if r.FormValue("model") != "asr-model" || r.FormValue("response_format") != "verbose_json" {
			t.Errorf("form = %v", r.Form)
		}
		file, _, err := r.FormFile("file")
		if err != nil {
			t.Fatalf("form file: %v", err)
		}
		defer file.Close()
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"text":"hello","language":"en","duration":1.25}`))
	}))
	defer server.Close()

	provider := NewOpenAIProvider(OpenAIConfig{
		ASRBaseURL: server.URL, ASRAPIKey: "key",
		ASRModel: "asr-model", Timeout: time.Second,
	})
	out, err := provider.Transcribe(context.Background(), TranscribeInput{
		Data: []byte("audio"), FileName: "voice.wav", ContentType: "audio/wav",
		Meta: Meta{TenantID: "t1", TraceID: "trace-1"},
	})
	if err != nil {
		t.Fatalf("transcribe: %v", err)
	}
	if out.Text != "hello" || out.Language != "en" || out.AudioSeconds != 1.25 {
		t.Fatalf("output = %+v", out)
	}
}

func TestOpenAIProviderSynthesize(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/audio/speech" {
			t.Errorf("path = %s", r.URL.Path)
		}
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		if body["model"] != "tts-model" || body["input"] != "read this" {
			t.Errorf("body = %+v", body)
		}
		w.Header().Set("Content-Type", "audio/mpeg")
		_, _ = w.Write([]byte("mp3-bytes"))
	}))
	defer server.Close()
	provider := NewOpenAIProvider(OpenAIConfig{
		TTSBaseURL: server.URL, TTSAPIKey: "key",
		TTSModel: "tts-model", Timeout: time.Second,
	})
	out, err := provider.Synthesize(context.Background(), SynthesisInput{
		Text: "read this", Voice: "voice", Format: "mp3",
	})
	if err != nil {
		t.Fatalf("synthesize: %v", err)
	}
	if string(out.Data) != "mp3-bytes" || out.ContentType != "audio/mpeg" {
		t.Fatalf("output = %+v", out)
	}
}

func TestOpenAIProviderDoesNotFallbackOnUpstreamFailure(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "down", http.StatusServiceUnavailable)
	}))
	defer server.Close()
	provider := NewOpenAIProvider(OpenAIConfig{
		ASRBaseURL: server.URL, ASRAPIKey: "key",
		ASRModel: "asr-model", Timeout: time.Second,
	})
	_, err := provider.Transcribe(context.Background(), TranscribeInput{
		Data: []byte("audio"), FileName: "voice.wav",
	})
	if err == nil || !strings.Contains(err.Error(), CodeCapabilityUnavailable) {
		t.Fatalf("error = %v, want CAPABILITY_UNAVAILABLE", err)
	}
}

func TestOpenAIProviderRoutesASRAndTTSToIndependentEndpoints(t *testing.T) {
	var asrCalls, ttsCalls int
	asrServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		asrCalls++
		if r.URL.Path != "/audio/transcriptions" {
			t.Errorf("ASR path = %s", r.URL.Path)
		}
		if r.Header.Get("Authorization") != "Bearer asr-key" {
			t.Errorf("ASR auth = %q", r.Header.Get("Authorization"))
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"text":"本地语音","language":"zh","duration":2.5,"device":"cuda","processing_ms":42}`))
	}))
	defer asrServer.Close()
	ttsServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ttsCalls++
		if r.URL.Path != "/audio/speech" {
			t.Errorf("TTS path = %s", r.URL.Path)
		}
		if r.Header.Get("Authorization") != "Bearer tts-key" {
			t.Errorf("TTS auth = %q", r.Header.Get("Authorization"))
		}
		w.Header().Set("Content-Type", "audio/wav")
		w.Header().Set("X-Speech-Device", "cuda")
		_, _ = w.Write([]byte("wav"))
	}))
	defer ttsServer.Close()

	provider := NewOpenAIProvider(OpenAIConfig{
		ASRBaseURL: asrServer.URL, ASRAPIKey: "asr-key", ASRModel: "large-v3-turbo",
		TTSBaseURL: ttsServer.URL, TTSAPIKey: "tts-key", TTSModel: "kokoro",
		Timeout: time.Second,
	})
	if !provider.ASRReady() || !provider.TTSReady() {
		t.Fatalf("provider readiness = asr:%v tts:%v", provider.ASRReady(), provider.TTSReady())
	}
	asr, err := provider.Transcribe(context.Background(), TranscribeInput{
		Data: []byte("wav"), FileName: "voice.wav",
	})
	if err != nil {
		t.Fatalf("transcribe: %v", err)
	}
	if asr.Text != "本地语音" || asr.Device != "cuda" || asr.ProcessingMS != 42 {
		t.Fatalf("ASR output = %+v", asr)
	}
	tts, err := provider.Synthesize(context.Background(), SynthesisInput{
		Text: "测试", Format: "wav",
	})
	if err != nil {
		t.Fatalf("synthesize: %v", err)
	}
	if tts.Device != "cuda" {
		t.Fatalf("TTS output = %+v", tts)
	}
	if asrCalls != 1 || ttsCalls != 1 {
		t.Fatalf("route calls = asr:%d tts:%d", asrCalls, ttsCalls)
	}
}

func TestOpenAIProviderMissingCapabilityDoesNotUseOtherEndpoint(t *testing.T) {
	var ttsCalls int
	ttsServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		ttsCalls++
		w.Header().Set("Content-Type", "audio/wav")
		_, _ = w.Write([]byte("wav"))
	}))
	defer ttsServer.Close()
	provider := NewOpenAIProvider(OpenAIConfig{
		TTSBaseURL: ttsServer.URL, TTSModel: "kokoro", Timeout: time.Second,
	})
	if provider.ASRReady() {
		t.Fatal("ASR must not borrow the TTS endpoint")
	}
	_, err := provider.Transcribe(context.Background(), TranscribeInput{
		Data: []byte("wav"), FileName: "voice.wav",
	})
	if err == nil || !strings.Contains(err.Error(), CodeCapabilityUnavailable) {
		t.Fatalf("ASR error = %v", err)
	}
	if ttsCalls != 0 {
		t.Fatalf("TTS endpoint was called %d times during an ASR request", ttsCalls)
	}
}
