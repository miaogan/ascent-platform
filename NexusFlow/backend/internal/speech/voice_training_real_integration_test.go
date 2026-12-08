package speech

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
	"github.com/nexusflow/nexusflow/backend/internal/platform/log"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

type syntheticTrainingManifest struct {
	ContainsHumanVoice bool `json:"contains_human_voice"`
	Reference          struct {
		Path string `json:"path"`
	} `json:"reference"`
	Samples []struct {
		Path       string `json:"path"`
		Transcript string `json:"transcript"`
		Language   string `json:"language"`
	} `json:"samples"`
}

// TestRealVoxCPMTrainingProductChain is opt-in because it runs the actual CUDA
// training entrypoint, PostgreSQL and the shared inference worker.
func TestRealVoxCPMTrainingProductChain(t *testing.T) {
	if os.Getenv("VOICE_REAL_TRAINING_TEST") != "1" {
		t.Skip("VOICE_REAL_TRAINING_TEST is not set")
	}
	dsn := os.Getenv("VOICE_TEST_DATABASE_URL")
	workerURL := os.Getenv("VOICE_TEST_WORKER_URL")
	workerToken := os.Getenv("VOICE_TEST_WORKER_TOKEN")
	corpus := os.Getenv("VOICE_TEST_TRAINING_CORPUS")
	objectsDir := os.Getenv("VOICE_TEST_OBJECT_STORE")
	if dsn == "" || workerURL == "" || workerToken == "" || corpus == "" || objectsDir == "" {
		t.Fatal("real training test environment is incomplete")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Minute)
	defer cancel()

	assets, err := asset.NewStore("postgres", dsn)
	if err != nil {
		t.Fatalf("asset store: %v", err)
	}
	defer assets.Close()
	objects, err := store.NewLocalObjectStore(objectsDir, "file://"+filepath.ToSlash(objectsDir))
	if err != nil {
		t.Fatalf("object store: %v", err)
	}
	voices, err := NewVoiceStore("postgres", dsn)
	if err != nil {
		t.Fatalf("voice store: %v", err)
	}
	defer voices.Close()
	dispatcher := NewVoiceDispatcher(
		assets, objects, VoiceDispatcherConfig{
			Endpoints: map[string]VoiceEngineEndpoint{
				VoiceEngineVoxCPM2: {URL: workerURL, Token: workerToken},
			},
			Timeout: 5 * time.Minute,
		},
	)
	provider := &RoutedProvider{Voice: dispatcher}
	service := NewService(
		assets, objects, provider, capability.NewMemoryStore(90), log.New("eris29-real"),
		ServiceConfig{
			ServiceToken: "service-token", RequestTimeout: 5 * time.Minute,
			MaxConcurrency: 1, MaxPending: 2, Voices: voices,
			Trainer: NewHTTPVoiceTrainer(workerURL, workerToken, 10*time.Minute).
				WithAssets(assets, objects),
		},
	)
	server := httptest.NewServer(service.Handler())
	defer server.Close()

	manifestRaw, err := os.ReadFile(filepath.Join(corpus, "manifest.json"))
	if err != nil {
		t.Fatalf("read synthetic manifest: %v", err)
	}
	var manifest syntheticTrainingManifest
	if err := json.Unmarshal(manifestRaw, &manifest); err != nil {
		t.Fatalf("decode synthetic manifest: %v", err)
	}
	if manifest.ContainsHumanVoice || len(manifest.Samples) == 0 {
		t.Fatal("real smoke requires the explicit synthetic, no-human-voice corpus")
	}
	referenceBytes, err := os.ReadFile(manifest.Reference.Path)
	if err != nil {
		t.Fatalf("read reference: %v", err)
	}
	reference, err := asset.CreateAudio(ctx, assets, objects, asset.Asset{
		TenantID: "eris29-" + uuid.NewString(), OwnerID: "voice-admin",
		Kind: asset.KindAudioInput, FileName: "synthetic-reference.wav",
		ContentType: "audio/wav",
	}, referenceBytes)
	if err != nil {
		t.Fatalf("store reference: %v", err)
	}
	tenantID := reference.TenantID
	samples := make([]map[string]any, 0, len(manifest.Samples))
	for index, item := range manifest.Samples {
		data, err := os.ReadFile(item.Path)
		if err != nil {
			t.Fatalf("read sample %d: %v", index, err)
		}
		saved, err := asset.CreateAudio(ctx, assets, objects, asset.Asset{
			TenantID: tenantID, OwnerID: "voice-admin", Kind: asset.KindAudioInput,
			FileName: fmt.Sprintf("synthetic-%02d.wav", index), ContentType: "audio/wav",
		}, data)
		if err != nil {
			t.Fatalf("store sample %d: %v", index, err)
		}
		samples = append(samples, map[string]any{
			"asset_id": saved.ID, "transcript": item.Transcript,
			"language": item.Language,
		})
	}

	profile := postJSON[struct {
		Profile VoiceProfile `json:"profile"`
	}](t, server.URL, tenantID, "/v1/voices/profiles", map[string]any{
		"name": "ERIS-29 synthetic training smoke", "account_id": "account-1",
		"persona_id": "persona-1", "project_id": "project-1",
		"reference_asset_id": reference.ID, "reference_source": "synthetic waveform",
		"authorization": map[string]any{
			"status": "verified", "source": "deterministic synthetic corpus; no human voice",
		},
	}).Profile
	postJSON[struct {
		Grant ProductGrant `json:"grant"`
	}](t, server.URL, tenantID, "/v1/voices/profiles/"+profile.ID+"/grants", map[string]any{
		"product_id": "code_learning", "account_id": "account-1",
		"persona_id": "persona-1", "project_id": "project-1",
	})
	job := postJSON[struct {
		Job TrainingJob `json:"training_job"`
	}](t, server.URL, tenantID,
		"/v1/voices/profiles/"+profile.ID+"/training-jobs", map[string]any{
			"engine": "voxcpm2", "executor": "voxcpm2_lora",
			"config": map[string]any{
				"reference_asset_id": reference.ID, "samples": samples,
				"language": "zh", "idempotency_key": "real-" + uuid.NewString(),
				"hyperparameters": map[string]any{
					"steps": 1, "batch_size": 1, "grad_accum": 1,
					"learning_rate": 0.0001, "lora_r": 2, "lora_alpha": 2,
					"save_interval": 1, "val_ratio": 0,
				},
			},
		}).Job

	ticker := time.NewTicker(2 * time.Second)
	defer ticker.Stop()
	for job.Status != TrainingSucceeded {
		select {
		case <-ctx.Done():
			t.Fatalf("training did not finish: %+v", job)
		case <-ticker.C:
		}
		job = getJSON[struct {
			Job TrainingJob `json:"training_job"`
		}](t, server.URL, tenantID, "/v1/voices/training-jobs/"+job.ID).Job
		if job.Status == TrainingFailed || job.Status == TrainingCancelled {
			t.Fatalf("training terminal state = %+v", job)
		}
	}
	checkpoint, _ := job.Metrics["checkpoint"].(map[string]any)
	if checkpoint["valid"] != true || checkpoint["changed_from_initialization"] != true {
		t.Fatalf("training checkpoint has no functional LoRA update: %+v", checkpoint)
	}
	if norm, _ := checkpoint["lora_b_l2_norm"].(float64); norm <= 0 {
		t.Fatalf("training checkpoint lora_B norm = %v", norm)
	}
	artifactID, _ := job.Metrics["artifact_asset_id"].(string)
	artifactSHA, _ := job.Metrics["artifact_sha256"].(string)
	if artifactID == "" || artifactSHA == "" {
		t.Fatalf("training metrics lack artifact provenance: %+v", job.Metrics)
	}
	artifactMeta, err := assets.Get(ctx, tenantID, artifactID)
	if err != nil || artifactMeta.SHA256 != artifactSHA ||
		artifactMeta.Kind != asset.KindVoiceModelArtifact {
		t.Fatalf("stored artifact = %+v, err=%v", artifactMeta, err)
	}
	version := postJSON[struct {
		Version VoiceModelVersion `json:"version"`
	}](t, server.URL, tenantID,
		"/v1/voices/profiles/"+profile.ID+"/versions", map[string]any{
			"engine": "voxcpm2", "mode": "trained", "artifact_asset_id": artifactID,
			"training_job_id": job.ID, "status": "ready",
			"quality": job.Metrics["inference"],
		}).Version
	version = postJSON[struct {
		Version VoiceModelVersion `json:"version"`
	}](t, server.URL, tenantID,
		"/v1/voices/profiles/"+profile.ID+"/versions/"+version.ID+"/publish",
		map[string]any{}).Version
	if version.Status != VoiceModelPublished || version.ArtifactAssetID != artifactID {
		t.Fatalf("published version = %+v", version)
	}
	tts := postJSON[TTSResponse](t, server.URL, tenantID, "/v1/tts", map[string]any{
		"text": "这是训练产物加载验证。", "voice_profile_id": profile.ID,
		"voice_model_version_id": version.ID, "product_id": "code_learning",
		"account_id": "account-1", "persona_id": "persona-1",
		"project_id": "project-1", "format": "wav",
	})
	_, audioReader, err := asset.Open(ctx, assets, objects, tenantID, tts.AssetID)
	if err != nil {
		t.Fatalf("open TTS output: %v", err)
	}
	audio, err := io.ReadAll(audioReader)
	audioReader.Close()
	if err != nil || !nonSilentPCM16WAV(audio) {
		t.Fatalf("TTS output is not non-silent PCM WAV: bytes=%d err=%v", len(audio), err)
	}
	evidence, _ := json.Marshal(map[string]any{
		"tenant_id": tenantID, "profile_id": profile.ID,
		"reference_asset_id": reference.ID, "training_job_id": job.ID,
		"artifact_asset_id": artifactID, "artifact_sha256": artifactSHA,
		"model_version_id": version.ID, "model_version": version.Version,
		"tts_asset_id": tts.AssetID, "metrics": job.Metrics,
	})
	t.Logf("ERIS29_REAL_EVIDENCE=%s", evidence)
}

func postJSON[T any](
	t *testing.T, baseURL, tenantID, path string, payload any,
) T {
	t.Helper()
	raw, _ := json.Marshal(payload)
	req, _ := http.NewRequest(http.MethodPost, baseURL+path, bytes.NewReader(raw))
	req.Header.Set("Authorization", "Bearer service-token")
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("x-tenant-id", tenantID)
	req.Header.Set("x-user-id", "voice-admin")
	req.Header.Set("x-request-id", uuid.NewString())
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatalf("POST %s: %v", path, err)
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		t.Fatalf("POST %s = %d %s", path, resp.StatusCode, body)
	}
	var out T
	if err := json.Unmarshal(body, &out); err != nil {
		t.Fatalf("decode POST %s: %v", path, err)
	}
	return out
}

func getJSON[T any](
	t *testing.T, baseURL, tenantID, path string,
) T {
	t.Helper()
	req, _ := http.NewRequest(http.MethodGet, baseURL+path, nil)
	req.Header.Set("Authorization", "Bearer service-token")
	req.Header.Set("x-tenant-id", tenantID)
	req.Header.Set("x-user-id", "voice-admin")
	req.Header.Set("x-request-id", uuid.NewString())
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatalf("GET %s: %v", path, err)
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET %s = %d %s", path, resp.StatusCode, body)
	}
	var out T
	if err := json.Unmarshal(body, &out); err != nil {
		t.Fatalf("decode GET %s: %v", path, err)
	}
	return out
}

func nonSilentPCM16WAV(raw []byte) bool {
	if len(raw) < 44 || string(raw[:4]) != "RIFF" || string(raw[8:12]) != "WAVE" {
		return false
	}
	offset := 12
	for offset+8 <= len(raw) {
		kind := string(raw[offset : offset+4])
		size := int(binary.LittleEndian.Uint32(raw[offset+4 : offset+8]))
		start := offset + 8
		if start+size > len(raw) {
			return false
		}
		if kind == "data" {
			if size < 2 {
				return false
			}
			peak := 0
			for index := start; index+1 < start+size; index += 2 {
				value := int(int16(binary.LittleEndian.Uint16(raw[index : index+2])))
				if absInt(value) > peak {
					peak = absInt(value)
				}
			}
			return peak > 100
		}
		offset = start + size + size%2
	}
	return false
}

func absInt(v int) int {
	if v < 0 {
		return -v
	}
	return v
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}
