package speech

import (
	"archive/zip"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/asset"
)

func TestVoxCPMTrainingRequiresUploadedDatasetAndTranscript(t *testing.T) {
	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: voiceReferenceWAV(750),
	})
	profile, _, _, _ := createVoiceFixture(t, service)

	rec := voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/training-jobs", "t1",
		`{"engine":"voxcpm2","executor":"voxcpm2_lora","config":{}}`,
	)
	if rec.Code != http.StatusBadRequest ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceTrainingDatasetRequired)) {
		t.Fatalf("reference-only training = %d %s", rec.Code, rec.Body.String())
	}

	sample, err := asset.CreateAudio(
		context.Background(), service.assets, service.objects, asset.Asset{
			TenantID: "t1", OwnerID: "voice-admin", Kind: asset.KindAudioInput,
			FileName: "sample.wav", ContentType: "audio/wav",
		}, voiceReferenceWAV(750),
	)
	if err != nil {
		t.Fatalf("create sample: %v", err)
	}
	body := `{"engine":"voxcpm2","executor":"voxcpm2_lora","config":{"dataset_asset_ids":["` +
		sample.ID + `"],"language":"zh"}}`
	rec = voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/training-jobs", "t1", body,
	)
	if rec.Code != http.StatusBadRequest ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceTrainingDatasetRequired)) {
		t.Fatalf("missing transcript = %d %s", rec.Code, rec.Body.String())
	}
}

func TestVoxCPMTrainingRejectsCrossTenantSample(t *testing.T) {
	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: voiceReferenceWAV(750),
	})
	profile, _, _, _ := createVoiceFixture(t, service)
	foreign, err := asset.CreateAudio(
		context.Background(), service.assets, service.objects, asset.Asset{
			TenantID: "t2", OwnerID: "other", Kind: asset.KindAudioInput,
			FileName: "foreign.wav", ContentType: "audio/wav",
		}, voiceReferenceWAV(750),
	)
	if err != nil {
		t.Fatalf("create foreign sample: %v", err)
	}
	body := `{"engine":"voxcpm2","executor":"voxcpm2_lora","config":{` +
		`"dataset_asset_ids":["` + foreign.ID + `"],"transcript":"foreign transcript"}}`
	rec := voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/training-jobs", "t1", body,
	)
	if rec.Code != http.StatusBadRequest ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceInvalidTrainingSampleID)) {
		t.Fatalf("cross-tenant sample = %d %s", rec.Code, rec.Body.String())
	}
}

func TestVoxCPMTrainingStreamsAssetsAndTranscripts(t *testing.T) {
	var metadata map[string]any
	var partNames []string
	worker := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/training-jobs" {
			t.Errorf("path = %s", r.URL.Path)
		}
		if err := r.ParseMultipartForm(16 << 20); err != nil {
			t.Errorf("parse multipart: %v", err)
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		if err := json.Unmarshal([]byte(r.FormValue("metadata")), &metadata); err != nil {
			t.Errorf("metadata: %v", err)
		}
		for name := range r.MultipartForm.File {
			partNames = append(partNames, name)
			file, _, err := r.FormFile(name)
			if err == nil {
				_, _ = io.Copy(io.Discard, file)
				file.Close()
			}
		}
		w.WriteHeader(http.StatusAccepted)
		_, _ = w.Write([]byte(`{"training_job":{"status":"queued"}}`))
	})
	server := httptest.NewServer(worker)
	defer server.Close()

	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: voiceReferenceWAV(750),
	})
	profile, _, _, _ := createVoiceFixture(t, service)
	sample, err := asset.CreateAudio(
		context.Background(), service.assets, service.objects, asset.Asset{
			TenantID: "t1", OwnerID: "voice-admin", Kind: asset.KindAudioInput,
			FileName: "sample.wav", ContentType: "audio/wav",
		}, voiceReferenceWAV(750),
	)
	if err != nil {
		t.Fatalf("create sample: %v", err)
	}
	trainer := NewHTTPVoiceTrainer(server.URL, "worker-token", time.Second).
		WithAssets(service.assets, service.objects)
	service.trainer = &recordingTrainer{trainer: trainer}
	body := `{"engine":"voxcpm2","executor":"voxcpm2_lora","config":{` +
		`"dataset_asset_ids":["` + sample.ID + `"],` +
		`"transcript":"authorized transcript","language":"zh",` +
		`"steps":1,"batch_size":1,"grad_accum":1}}`
	rec := voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/training-jobs", "t1", body,
	)
	if rec.Code != http.StatusCreated {
		t.Fatalf("create training = %d %s", rec.Code, rec.Body.String())
	}
	if metadata["reference_asset_id"] == "" || metadata["job_id"] == "" {
		t.Fatalf("multipart metadata = %+v", metadata)
	}
	samples, _ := metadata["samples"].([]any)
	if len(samples) != 1 {
		t.Fatalf("metadata samples = %+v", metadata["samples"])
	}
	sampleMetadata, _ := samples[0].(map[string]any)
	if sampleMetadata["asset_id"] != sample.ID ||
		sampleMetadata["transcript"] != "authorized transcript" ||
		sampleMetadata["sha256"] != sample.SHA256 {
		t.Fatalf("sample metadata = %+v", sampleMetadata)
	}
	joined := strings.Join(partNames, ",")
	if !strings.Contains(joined, "reference") || !strings.Contains(joined, "sample_0000") {
		t.Fatalf("multipart files = %v", partNames)
	}
	encoded, _ := json.Marshal(metadata)
	if bytes.Contains(encoded, []byte(`D:\\`)) || bytes.Contains(encoded, []byte(`/D:/`)) {
		t.Fatalf("worker received a host path: %s", encoded)
	}
}

func TestVoiceArtifactMustContainLoadableCheckpointMembers(t *testing.T) {
	var raw bytes.Buffer
	bundle := zip.NewWriter(&raw)
	for name, payload := range map[string]string{
		"artifact_manifest.json":              `{"schema":"voice-training-artifact/v1"}`,
		"checkpoint/lora_weights.safetensors": "weights",
		"metrics.json":                        `{}`,
		"provenance.json":                     `{}`,
	} {
		writer, err := bundle.Create(name)
		if err != nil {
			t.Fatalf("create zip member: %v", err)
		}
		_, _ = writer.Write([]byte(payload))
	}
	if err := bundle.Close(); err != nil {
		t.Fatalf("close zip: %v", err)
	}
	_, _, err := validateVoiceArtifact(
		bytes.NewReader(raw.Bytes()), int64(raw.Len()), "",
	)
	if err == nil || !strings.Contains(err.Error(), "checkpoint/lora_config.json") {
		t.Fatalf("missing lora config error = %v", err)
	}

	raw.Reset()
	bundle = zip.NewWriter(&raw)
	for name, payload := range map[string]string{
		"artifact_manifest.json":              `{"schema":"voice-training-artifact/v1"}`,
		"checkpoint/lora_config.json":         `{"lora_config":{}}`,
		"checkpoint/lora_weights.safetensors": "weights",
		"metrics.json":                        `{}`,
		"provenance.json":                     `{}`,
	} {
		writer, err := bundle.Create(name)
		if err != nil {
			t.Fatalf("create valid zip member: %v", err)
		}
		_, _ = writer.Write([]byte(payload))
	}
	if err := bundle.Close(); err != nil {
		t.Fatalf("close valid zip: %v", err)
	}
	_, _, err = validateVoiceArtifact(
		bytes.NewReader(raw.Bytes()), int64(raw.Len()), strings.Repeat("0", 64),
	)
	if err == nil || !strings.Contains(err.Error(), "SHA-256") {
		t.Fatalf("artifact SHA error = %v", err)
	}
}

func TestVoxCPMTrainingDuplicateIdempotencyKeyIsRejected(t *testing.T) {
	worker := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusAccepted)
		_, _ = w.Write([]byte(`{"training_job":{"status":"queued"}}`))
	})
	server := httptest.NewServer(worker)
	defer server.Close()
	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: voiceReferenceWAV(750),
	})
	profile, _, _, _ := createVoiceFixture(t, service)
	sample, err := asset.CreateAudio(
		context.Background(), service.assets, service.objects, asset.Asset{
			TenantID: "t1", OwnerID: "voice-admin", Kind: asset.KindAudioInput,
			FileName: "sample.wav", ContentType: "audio/wav",
		}, voiceReferenceWAV(750),
	)
	if err != nil {
		t.Fatalf("create sample: %v", err)
	}
	trainer := NewHTTPVoiceTrainer(server.URL, "worker-token", time.Second).
		WithAssets(service.assets, service.objects)
	service.trainer = &recordingTrainer{trainer: trainer}
	body := `{"engine":"voxcpm2","executor":"voxcpm2_lora","config":{` +
		`"dataset_asset_ids":["` + sample.ID + `"],` +
		`"transcript":"authorized transcript","idempotency_key":"stable-1"}}`
	path := "/v1/voices/profiles/" + profile.ID + "/training-jobs"
	first := voiceCall(t, service, http.MethodPost, path, "t1", body)
	if first.Code != http.StatusCreated {
		t.Fatalf("first training = %d %s", first.Code, first.Body.String())
	}
	second := voiceCall(t, service, http.MethodPost, path, "t1", body)
	if second.Code != http.StatusConflict ||
		!bytes.Contains(second.Body.Bytes(), []byte(CodeVoiceTrainingDuplicate)) {
		t.Fatalf("duplicate training = %d %s", second.Code, second.Body.String())
	}
}
