package workflow

import (
	"context"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
	"github.com/nexusflow/nexusflow/backend/internal/platform/log"
	"github.com/nexusflow/nexusflow/backend/internal/speech"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

type workflowSpeechProvider struct{}

func (workflowSpeechProvider) Name() string     { return "workflow-test-provider" }
func (workflowSpeechProvider) ASRModel() string { return "test-asr" }
func (workflowSpeechProvider) TTSModel() string { return "test-tts" }
func (workflowSpeechProvider) ASRReady() bool   { return true }
func (workflowSpeechProvider) TTSReady() bool   { return true }
func (workflowSpeechProvider) Transcribe(context.Context, speech.TranscribeInput) (speech.Transcription, error) {
	return speech.Transcription{Text: "hello from speech", Language: "en", AudioSeconds: 1.2}, nil
}
func (workflowSpeechProvider) Synthesize(context.Context, speech.SynthesisInput) (speech.Synthesis, error) {
	return speech.Synthesis{
		Data: []byte("RIFF\x00\x00\x00\x00WAVEworkflow-output"), ContentType: "audio/wav",
	}, nil
}

func TestSpeechVerticalSlicePassesAssetIDsThroughDAG(t *testing.T) {
	objects, err := store.NewLocalObjectStore(t.TempDir(), "memory://objects")
	if err != nil {
		t.Fatalf("object store: %v", err)
	}
	assets := asset.NewMemoryStore()
	input, err := asset.CreateAudio(context.Background(), assets, objects, asset.Asset{
		TenantID: "t1", OwnerID: "u1", Kind: asset.KindAudioInput,
		FileName: "input.wav", ContentType: "audio/wav",
	}, []byte("RIFF\x00\x00\x00\x00WAVEinput"))
	if err != nil {
		t.Fatalf("create input asset: %v", err)
	}
	service := speech.NewService(
		assets, objects, workflowSpeechProvider{}, capability.NewMemoryStore(90),
		log.New("workflow-speech-test"),
		speech.ServiceConfig{
			ServiceToken: "service-token", RequestTimeout: time.Second,
			MaxConcurrency: 1, MaxPending: 2,
		},
	)
	server := httptest.NewServer(service.Handler())
	defer server.Close()
	client := speech.NewClient(server.URL, "service-token", time.Second)

	registry := NewRegistry()
	registry.Register(ASRNode{Client: client})
	registry.Register(TTSNode{Client: client})
	engine := NewEngine(registry, log.New("workflow-speech-test"))
	result, err := engine.RunWithOptions(context.Background(), &DAG{
		Name: "speech-roundtrip",
		Nodes: []NodeSpec{
			{ID: "transcribe", Type: "asr", Config: map[string]any{"language": "en"}},
			{ID: "synthesize", Type: "tts", Config: map[string]any{
				"text_from": "transcribe.text", "format": "wav",
			}},
		},
		Edges: []Edge{{From: "transcribe", To: "synthesize"}},
	}, map[string]any{"asset_id": input.ID}, RunOptions{
		Meta: Meta{TenantID: "t1", UserID: "u1", TraceID: "trace-1", RequestID: "request-1"},
	})
	if err != nil {
		t.Fatalf("run speech DAG: %v", err)
	}
	if result.Output["transcribe.text"] != "hello from speech" {
		t.Fatalf("transcript output = %+v", result.Output)
	}
	outputID, _ := result.Output["synthesize.asset_id"].(string)
	if outputID == "" || outputID == input.ID {
		t.Fatalf("synthesized asset id = %q", outputID)
	}
	_, outputReader, err := asset.Open(context.Background(), assets, objects, "t1", outputID)
	if err != nil {
		t.Fatalf("open synthesized asset: %v", err)
	}
	_ = outputReader.Close()
	for _, result := range result.Results {
		for key := range result.Output {
			if key == "base64" || key == "audio_base64" {
				t.Fatalf("audio leaked into workflow output: %+v", result.Output)
			}
		}
	}
}

func TestSpeechTTSThenASRPassesOnlyAssetIDsThroughDAG(t *testing.T) {
	objects, err := store.NewLocalObjectStore(t.TempDir(), "memory://objects")
	if err != nil {
		t.Fatalf("object store: %v", err)
	}
	assets := asset.NewMemoryStore()
	service := speech.NewService(
		assets, objects, workflowSpeechProvider{}, capability.NewMemoryStore(90),
		log.New("workflow-speech-test"),
		speech.ServiceConfig{
			ServiceToken: "service-token", RequestTimeout: time.Second,
			MaxConcurrency: 1, MaxPending: 2,
		},
	)
	server := httptest.NewServer(service.Handler())
	defer server.Close()
	client := speech.NewClient(server.URL, "service-token", time.Second)

	registry := NewRegistry()
	registry.Register(TTSNode{Client: client})
	registry.Register(ASRNode{Client: client})
	engine := NewEngine(registry, log.New("workflow-speech-test"))
	result, err := engine.RunWithOptions(context.Background(), &DAG{
		Name: "speech-tts-asr-roundtrip",
		Nodes: []NodeSpec{
			{ID: "synthesize", Type: "tts", Config: map[string]any{
				"text_from": "prompt", "format": "wav", "voice": "voice-1",
			}},
			{ID: "transcribe", Type: "asr", Config: map[string]any{
				"asset_id_from": "synthesize.asset_id", "language": "en",
			}},
		},
		Edges: []Edge{{From: "synthesize", To: "transcribe"}},
	}, map[string]any{"prompt": "read this"}, RunOptions{
		Meta: Meta{TenantID: "t1", UserID: "u1", TraceID: "trace-1", RequestID: "request-1"},
	})
	if err != nil {
		t.Fatalf("run TTS -> ASR DAG: %v", err)
	}
	outputID, _ := result.Output["synthesize.asset_id"].(string)
	if outputID == "" {
		t.Fatalf("synthesized asset id missing: %+v", result.Output)
	}
	if result.Output["transcribe.asset_id"] != outputID ||
		result.Output["transcribe.text"] != "hello from speech" {
		t.Fatalf("roundtrip output = %+v", result.Output)
	}
	for _, step := range result.Results {
		for key, value := range step.Output {
			if key == "base64" || key == "audio_base64" {
				t.Fatalf("audio leaked into workflow output: %+v", value)
			}
		}
	}
}
