package speech

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

func TestVoiceDispatcherUsesResolvedEngineAndStableAssets(t *testing.T) {
	var metadata engineSynthesisMetadata
	var referenceBytes []byte
	worker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer engine-token" {
			t.Errorf("authorization = %q", r.Header.Get("Authorization"))
		}
		if err := r.ParseMultipartForm(4 << 20); err != nil {
			t.Errorf("parse multipart: %v", err)
			http.Error(w, "bad form", http.StatusBadRequest)
			return
		}
		if err := json.Unmarshal([]byte(r.FormValue("metadata")), &metadata); err != nil {
			t.Errorf("metadata: %v", err)
		}
		file, _, err := r.FormFile("reference")
		if err != nil {
			t.Errorf("reference: %v", err)
		} else {
			referenceBytes, _ = io.ReadAll(file)
			file.Close()
		}
		w.Header().Set("Content-Type", "audio/wav")
		w.Header().Set("x-voice-device", "cuda-test")
		_, _ = w.Write(voiceReferenceWAV(750))
	}))
	defer worker.Close()

	legacy := &fakeProvider{audio: voiceReferenceWAV(750)}
	objects, err := store.NewLocalObjectStore(t.TempDir(), "memory://objects")
	if err != nil {
		t.Fatal(err)
	}
	assets := asset.NewMemoryStore()
	dispatcher := NewVoiceDispatcher(
		assets, objects, VoiceDispatcherConfig{
			Endpoints: map[string]VoiceEngineEndpoint{
				VoiceEngineVoxCPM2: {URL: worker.URL, Token: "engine-token"},
			},
		},
	)
	service := NewService(
		assets, objects, &RoutedProvider{Legacy: legacy, Voice: dispatcher},
		nil, nil, ServiceConfig{ServiceToken: "service-token", RequestTimeout: 5 * time.Second},
	)
	profile, _, version, reference := createVoiceFixture(t, service)

	body, _ := json.Marshal(TTSRequest{
		Text: "real dispatcher", VoiceProfileID: profile.ID,
		VoiceModelVersionID: version.ID, ProductID: "code_learning",
		AccountID: "account-1", PersonaID: "persona-1", ProjectID: "project-1",
		Format: "wav",
	})
	rec := voiceCall(t, service, http.MethodPost, "/v1/tts", "t1", string(body))
	if rec.Code != http.StatusOK {
		t.Fatalf("tts = %d %s", rec.Code, rec.Body.String())
	}
	if metadata.Engine != VoiceEngineVoxCPM2 ||
		metadata.VoiceModelVersionID != version.ID ||
		metadata.VoiceProfileID != profile.ID ||
		metadata.ReferenceAssetID != reference.ID ||
		metadata.ProductID != "code_learning" {
		t.Fatalf("worker metadata = %+v", metadata)
	}
	if !bytes.HasPrefix(referenceBytes, []byte("RIFF")) {
		t.Fatalf("worker did not receive the reference asset")
	}
	var out TTSResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		t.Fatalf("decode response: %v", err)
	}
	if out.Device != "cuda-test" || out.VoiceModelVersionID != version.ID {
		t.Fatalf("tts provenance = %+v", out)
	}
}

func TestVoiceDispatcherFailsClosedWhenSelectedEngineIsMissing(t *testing.T) {
	legacy := &fakeProvider{audio: voiceReferenceWAV(750)}
	objects, err := store.NewLocalObjectStore(t.TempDir(), "memory://objects")
	if err != nil {
		t.Fatal(err)
	}
	assets := asset.NewMemoryStore()
	dispatcher := NewVoiceDispatcher(
		assets, objects, VoiceDispatcherConfig{
			Endpoints: map[string]VoiceEngineEndpoint{
				VoiceEngineVoxCPM2: {URL: "http://127.0.0.1:1"},
			},
		},
	)
	service := NewService(
		assets, objects, &RoutedProvider{Legacy: legacy, Voice: dispatcher},
		nil, nil, ServiceConfig{ServiceToken: "service-token", RequestTimeout: 5 * time.Second},
	)
	profile, _, version, _ := createVoiceFixture(t, service)
	items := service.voices.(*MemoryVoiceStore).versions[voiceProfileKey("t1", profile.ID)]
	for i := range items {
		if items[i].ID == version.ID {
			items[i].Engine = VoiceEngineRVC
		}
	}

	body, _ := json.Marshal(TTSRequest{
		Text: "missing engine", VoiceProfileID: profile.ID,
		VoiceModelVersionID: version.ID, ProductID: "code_learning",
		AccountID: "account-1", PersonaID: "persona-1", ProjectID: "project-1",
		Format: "wav",
	})
	rec := voiceCall(t, service, http.MethodPost, "/v1/tts", "t1", string(body))
	if rec.Code != http.StatusServiceUnavailable ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceEngineUnavailable)) {
		t.Fatalf("missing engine = %d %s", rec.Code, rec.Body.String())
	}
}
