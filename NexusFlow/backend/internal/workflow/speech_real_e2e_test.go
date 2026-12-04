package workflow

import (
	"context"
	"encoding/json"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
	"unicode"

	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
	"github.com/nexusflow/nexusflow/backend/internal/platform/log"
	"github.com/nexusflow/nexusflow/backend/internal/speech"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

// TestRealLocalSpeechTTSASRRoundTrip runs only when SPEECH_REAL_E2E=1 and both
// model endpoints are provided. CI does not carry model weights, so a skip is
// explicit rather than evidence of a successful real inference.
func TestRealLocalSpeechTTSASRRoundTrip(t *testing.T) {
	if os.Getenv("SPEECH_REAL_E2E") != "1" {
		t.Skip("set SPEECH_REAL_E2E=1 with live local ASR/TTS endpoints to run real inference")
	}
	asrBaseURL := strings.TrimSpace(os.Getenv("SPEECH_REAL_ASR_BASE_URL"))
	ttsBaseURL := strings.TrimSpace(os.Getenv("SPEECH_REAL_TTS_BASE_URL"))
	if asrBaseURL == "" || ttsBaseURL == "" {
		t.Fatal("SPEECH_REAL_ASR_BASE_URL and SPEECH_REAL_TTS_BASE_URL are required")
	}
	text := strings.TrimSpace(os.Getenv("SPEECH_REAL_E2E_TEXT"))
	if text == "" {
		text = "欢迎使用本地语音识别系统。今天天气很好。"
	}
	voice := strings.TrimSpace(os.Getenv("SPEECH_REAL_E2E_VOICE"))
	if voice == "" {
		voice = "zf_001"
	}
	asrModel := strings.TrimSpace(os.Getenv("SPEECH_REAL_ASR_MODEL"))
	if asrModel == "" {
		asrModel = "large-v3-turbo"
	}
	ttsModel := strings.TrimSpace(os.Getenv("SPEECH_REAL_TTS_MODEL"))
	if ttsModel == "" {
		ttsModel = "kokoro"
	}
	provider := speech.NewOpenAIProvider(speech.OpenAIConfig{
		ASRBaseURL: asrBaseURL, ASRAPIKey: os.Getenv("SPEECH_REAL_ASR_API_KEY"),
		TTSBaseURL: ttsBaseURL, TTSAPIKey: os.Getenv("SPEECH_REAL_TTS_API_KEY"),
		ASRModel: asrModel, TTSModel: ttsModel, Timeout: 3 * time.Minute,
	})
	if !provider.ASRReady() || !provider.TTSReady() {
		t.Fatalf("real provider readiness = asr:%v tts:%v", provider.ASRReady(), provider.TTSReady())
	}

	objects, err := store.NewLocalObjectStore(t.TempDir(), "memory://objects")
	if err != nil {
		t.Fatalf("object store: %v", err)
	}
	assets := asset.NewMemoryStore()
	service := speech.NewService(
		assets, objects, provider, capability.NewMemoryStore(90),
		log.New("real-speech-e2e"),
		speech.ServiceConfig{
			ServiceToken: "real-e2e", RequestTimeout: 3 * time.Minute,
			MaxConcurrency: 1, MaxPending: 1,
		},
	)
	server := httptest.NewServer(service.Handler())
	defer server.Close()
	client := speech.NewClient(server.URL, "real-e2e", 4*time.Minute)

	registry := NewRegistry()
	registry.Register(TTSNode{Client: client})
	registry.Register(ASRNode{Client: client})
	engine := NewEngine(registry, log.New("real-speech-e2e"))
	result, err := engine.RunWithOptions(context.Background(), &DAG{
		Name: "real-speech-tts-asr",
		Nodes: []NodeSpec{
			{ID: "synthesize", Type: "tts", Config: map[string]any{
				"text": text, "format": "wav", "voice": voice,
			}},
			{ID: "transcribe", Type: "asr", Config: map[string]any{
				"asset_id_from": "synthesize.asset_id",
				"language":      "zh",
				"prompt":        "这是本地语音识别闭环测试。",
			}},
		},
		Edges: []Edge{{From: "synthesize", To: "transcribe"}},
	}, map[string]any{}, RunOptions{
		Meta: Meta{TenantID: "real-e2e", UserID: "local", TraceID: "real-speech-e2e"},
	})
	if err != nil {
		t.Fatalf("run real TTS -> ASR DAG: %v", err)
	}

	outputID, _ := result.Output["synthesize.asset_id"].(string)
	transcript, _ := result.Output["transcribe.text"].(string)
	if outputID == "" || strings.TrimSpace(transcript) == "" {
		t.Fatalf("real roundtrip output = %+v", result.Output)
	}
	a, err := assets.Get(context.Background(), "real-e2e", outputID)
	if err != nil {
		t.Fatalf("get synthesized asset: %v", err)
	}
	normalized := normalizeRealSpeechText(transcript)
	if !strings.Contains(normalized, "天气") || !strings.Contains(normalized, "语音") {
		t.Fatalf("transcript %q lost expected Chinese keywords", transcript)
	}
	summary, _ := json.Marshal(map[string]any{
		"input_text":      text,
		"tts_asset_id":    outputID,
		"wav_size_bytes":  a.SizeBytes,
		"wav_sha256":      a.SHA256,
		"audio_seconds":   result.Output["transcribe.audio_seconds"],
		"asr_text":        transcript,
		"asr_model":       result.Output["transcribe.model"],
		"asr_device":      result.Output["transcribe.device"],
		"tts_model":       result.Output["synthesize.model"],
		"tts_device":      result.Output["synthesize.device"],
		"asr_provider_ms": result.Output["transcribe.provider_ms"],
		"asr_total_ms":    result.Output["transcribe.duration_ms"],
		"tts_total_ms":    result.Output["synthesize.latency_ms"],
	})
	t.Logf("real local speech evidence: %s", summary)
}

func normalizeRealSpeechText(value string) string {
	// Whisper can return Traditional Chinese for a Simplified input. Fold the
	// characters needed by this semantic assertion rather than requiring an
	// exact script or punctuation match.
	fold := map[rune]rune{
		'歡': '欢', '語': '语', '識': '识', '統': '统', '氣': '气',
		'別': '别', '聲': '声', '這': '这', '開': '开', '關': '关',
		'嗎': '吗', '裡': '里', '轉': '转',
	}
	var out strings.Builder
	for _, r := range value {
		if replacement, ok := fold[r]; ok {
			r = replacement
		}
		if unicode.IsLetter(r) || unicode.IsNumber(r) {
			out.WriteRune(r)
		}
	}
	return out.String()
}
