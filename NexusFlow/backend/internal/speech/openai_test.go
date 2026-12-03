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

	provider := NewOpenAIProvider(server.URL, "key", "asr-model", "tts-model", time.Second)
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
	provider := NewOpenAIProvider(server.URL, "key", "asr-model", "tts-model", time.Second)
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
	provider := NewOpenAIProvider(server.URL, "key", "asr-model", "tts-model", time.Second)
	_, err := provider.Transcribe(context.Background(), TranscribeInput{
		Data: []byte("audio"), FileName: "voice.wav",
	})
	if err == nil || !strings.Contains(err.Error(), CodeCapabilityUnavailable) {
		t.Fatalf("error = %v, want CAPABILITY_UNAVAILABLE", err)
	}
}
