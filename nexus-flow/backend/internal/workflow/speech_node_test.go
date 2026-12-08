package workflow

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/speech"
)

func speechNodeServer(t *testing.T, asr, tts string) *httptest.Server {
	t.Helper()
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer service-token" ||
			r.Header.Get("x-tenant-id") != "t1" || r.Header.Get("x-trace-id") != "trace-1" {
			t.Errorf("headers = %v", r.Header)
		}
		switch r.URL.Path {
		case "/v1/asr":
			var body speech.ASRRequest
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body.AssetID != "asset-input" {
				t.Errorf("asr asset = %q", body.AssetID)
			}
			if strings.Contains(r.Header.Get("Content-Type"), "base64") {
				t.Error("unexpected base64 content")
			}
			_, _ = w.Write([]byte(asr))
		case "/v1/tts":
			var body speech.TTSRequest
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body.Text != "read this" {
				t.Errorf("tts text = %q", body.Text)
			}
			_, _ = w.Write([]byte(tts))
		default:
			http.NotFound(w, r)
		}
	}))
}

func TestASRNodePassesAssetIDAndReturnsTranscript(t *testing.T) {
	server := speechNodeServer(t, `{"text":"hello","language":"en","asset_id":"asset-input","model":"asr","provider":"test","duration_ms":12,"audio_seconds":1,"billable_units":1000,"billing_unit":"audio_millisecond","trace_id":"trace-1"}`, "{}")
	defer server.Close()
	ec := NewExecutionContext(map[string]any{"asset_id": "asset-input"})
	ec.SetMeta(Meta{TenantID: "t1", UserID: "u1", TraceID: "trace-1"})
	out, err := (ASRNode{Client: speech.NewClient(server.URL, "service-token", time.Second)}).
		Run(context.Background(), ec, map[string]any{"language": "en"})
	if err != nil {
		t.Fatalf("asr node: %v", err)
	}
	if out["text"] != "hello" || out["asset_id"] != "asset-input" {
		t.Fatalf("output = %+v", out)
	}
}

func TestTTSNodeReturnsAssetID(t *testing.T) {
	server := speechNodeServer(t, "{}", `{"asset_id":"asset-output","content_type":"audio/mpeg","size_bytes":10,"model":"tts","voice":"alloy","provider":"test","latency_ms":9,"billable_units":9,"billing_unit":"character","trace_id":"trace-1"}`)
	defer server.Close()
	ec := NewExecutionContext(map[string]any{"answer": "read this"})
	ec.SetMeta(Meta{TenantID: "t1", UserID: "u1", TraceID: "trace-1"})
	out, err := (TTSNode{Client: speech.NewClient(server.URL, "service-token", time.Second)}).
		Run(context.Background(), ec, map[string]any{"text_from": "answer", "format": "mp3"})
	if err != nil {
		t.Fatalf("tts node: %v", err)
	}
	if out["asset_id"] != "asset-output" {
		t.Fatalf("output = %+v", out)
	}
}

func TestSpeechNodesFailClosedWithoutService(t *testing.T) {
	ec := NewExecutionContext(map[string]any{"asset_id": "asset-input", "text": "hello"})
	if _, err := (ASRNode{}).Run(context.Background(), ec, nil); err == nil ||
		!strings.Contains(err.Error(), speech.CodeCapabilityUnavailable) {
		t.Fatalf("asr error = %v", err)
	}
	if _, err := (TTSNode{}).Run(context.Background(), ec, nil); err == nil ||
		!strings.Contains(err.Error(), speech.CodeCapabilityUnavailable) {
		t.Fatalf("tts error = %v", err)
	}
}
