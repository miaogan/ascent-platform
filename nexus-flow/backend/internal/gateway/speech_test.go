package gateway

import (
	"bytes"
	"encoding/json"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/apikey"
	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/speech"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

func TestAudioAssetUploadAndScopedDownload(t *testing.T) {
	g := newIdentityGateway(t)
	objects, err := store.NewLocalObjectStore(t.TempDir(), "memory://objects")
	if err != nil {
		t.Fatalf("object store: %v", err)
	}
	g.objects = objects
	g.assets = asset.NewMemoryStore()
	h := g.Router()
	admin := loginToken(t, h, "admin", "admin123")

	audio := []byte("RIFF\x00\x00\x00\x00WAVEaudio")
	var body bytes.Buffer
	form := multipart.NewWriter(&body)
	part, _ := form.CreateFormFile("file", "voice.wav")
	_, _ = part.Write(audio)
	_ = form.Close()
	req := httptest.NewRequest(http.MethodPost, "/v1/assets", &body)
	req.Header.Set("Content-Type", form.FormDataContentType())
	req.Header.Set("Authorization", "Bearer "+admin)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusCreated {
		t.Fatalf("upload = %d %s", rec.Code, rec.Body.String())
	}
	var uploaded struct {
		Asset asset.Asset `json:"asset"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &uploaded); err != nil || uploaded.Asset.ID == "" {
		t.Fatalf("upload response = %s err=%v", rec.Body.String(), err)
	}

	rec = call(t, h, http.MethodGet, "/v1/assets/"+uploaded.Asset.ID, admin, nil)
	if rec.Code != http.StatusOK || !bytes.Equal(rec.Body.Bytes(), audio) {
		t.Fatalf("download = %d body=%q", rec.Code, rec.Body.String())
	}
	if rec.Header().Get("Content-Type") != "audio/wav" ||
		rec.Header().Get("X-Content-Type-Options") != "nosniff" {
		t.Fatalf("download headers = %v", rec.Header())
	}
}

func TestVoiceArtifactUploadUsesOpaqueAModelAsset(t *testing.T) {
	g := newIdentityGateway(t)
	objects, err := store.NewLocalObjectStore(t.TempDir(), "memory://objects")
	if err != nil {
		t.Fatalf("object store: %v", err)
	}
	g.objects = objects
	g.assets = asset.NewMemoryStore()
	h := g.Router()
	admin := loginToken(t, h, "admin", "admin123")

	var body bytes.Buffer
	form := multipart.NewWriter(&body)
	part, _ := form.CreateFormFile("file", "speaker.safetensors")
	_, _ = part.Write([]byte("model weights"))
	_ = form.Close()
	req := httptest.NewRequest(http.MethodPost, "/v1/voices/artifacts", &body)
	req.Header.Set("Content-Type", form.FormDataContentType())
	req.Header.Set("Authorization", "Bearer "+admin)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusCreated ||
		!strings.Contains(rec.Body.String(), asset.KindVoiceModelArtifact) {
		t.Fatalf("voice artifact upload = %d %s", rec.Code, rec.Body.String())
	}
}

func TestGatewaySpeechProxyPreservesIdentityAndErrors(t *testing.T) {
	speechServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer speech-token" {
			t.Errorf("auth = %q", r.Header.Get("Authorization"))
		}
		if r.Header.Get("x-tenant-id") != "default" || r.Header.Get("x-user-id") == "" {
			t.Errorf("identity headers = %v", r.Header)
		}
		if r.URL.Path == "/v1/tts" {
			var body speech.TTSRequest
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body.Text != "hello" {
				t.Errorf("text = %q", body.Text)
			}
			_, _ = w.Write([]byte(`{"asset_id":"asset-out","content_type":"audio/mpeg","size_bytes":10,"model":"tts","voice":"alloy","provider":"test","latency_ms":8,"billable_units":5,"billing_unit":"character","trace_id":"trace"}`))
			return
		}
		http.Error(w, `{"error":{"code":"CAPABILITY_UNAVAILABLE","message":"down","retryable":true}}`, http.StatusServiceUnavailable)
	}))
	defer speechServer.Close()

	g := newIdentityGateway(t)
	g.speech = speech.NewClient(speechServer.URL, "speech-token", time.Second)
	h := g.Router()
	admin := loginToken(t, h, "admin", "admin123")

	rec := call(t, h, http.MethodPost, "/v1/audio/speech", admin, map[string]any{
		"text": "hello", "format": "mp3",
	})
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), "asset-out") {
		t.Fatalf("tts = %d %s", rec.Code, rec.Body.String())
	}
	rec = call(t, h, http.MethodPost, "/v1/audio/transcriptions", admin, map[string]any{
		"asset_id": "asset-in",
	})
	if rec.Code != http.StatusServiceUnavailable ||
		!strings.Contains(rec.Body.String(), speech.CodeCapabilityUnavailable) {
		t.Fatalf("asr = %d %s", rec.Code, rec.Body.String())
	}
}

func TestGatewaySpeechUnavailableIsStructured(t *testing.T) {
	g := newIdentityGateway(t)
	h := g.Router()
	admin := loginToken(t, h, "admin", "admin123")
	rec := call(t, h, http.MethodPost, "/v1/audio/speech", admin, map[string]any{"text": "hello"})
	if rec.Code != http.StatusServiceUnavailable ||
		!strings.Contains(rec.Body.String(), speech.CodeCapabilityUnavailable) {
		t.Fatalf("tts = %d %s", rec.Code, rec.Body.String())
	}
}

func TestGatewaySpeechAcceptsScopedAPIKey(t *testing.T) {
	speechServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`{"asset_id":"asset-out","content_type":"audio/mpeg","size_bytes":10,"model":"tts","voice":"alloy","provider":"test","latency_ms":8,"billable_units":5,"billing_unit":"character","trace_id":"trace"}`))
	}))
	defer speechServer.Close()

	g := newIdentityGateway(t)
	keys := apikey.NewMemoryStore()
	g.apiKeys = keys
	g.speech = speech.NewClient(speechServer.URL, "speech-token", time.Second)
	plain, _ := createTestKey(t, keys, nil, []string{apikey.ScopeSpeechUse})
	rec := call(t, g.Router(), http.MethodPost, "/v1/audio/speech", plain, map[string]any{
		"text": "hello",
	})
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), "asset-out") {
		t.Fatalf("speech api key = %d %s", rec.Code, rec.Body.String())
	}
}

func TestGatewayVoiceControlPlaneRequiresManagePermissionAndPreservesIdentity(t *testing.T) {
	var paths []string
	speechServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		paths = append(paths, r.Method+" "+r.URL.Path)
		if r.Header.Get("Authorization") != "Bearer speech-token" ||
			r.Header.Get("x-tenant-id") != "default" ||
			r.Header.Get("x-user-id") == "" {
			t.Errorf("identity headers = %v", r.Header)
		}
		switch r.URL.Path {
		case "/v1/voices/profiles":
			_, _ = w.Write([]byte(`{"profile":{"voice_profile_id":"vp-1","tenant_id":"default","name":"narrator","state":"active"}}`))
		case "/v1/voices/profiles/vp-1":
			_, _ = w.Write([]byte(`{"profile":{"voice_profile_id":"vp-1","tenant_id":"default","name":"narrator","state":"active"},"grants":[],"versions":[]}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer speechServer.Close()

	g := newIdentityGateway(t)
	g.speech = speech.NewClient(speechServer.URL, "speech-token", time.Second)
	h := g.Router()
	admin := loginToken(t, h, "admin", "admin123")

	rec := call(t, h, http.MethodPost, "/v1/voices/profiles", admin, map[string]any{
		"name": "narrator",
	})
	if rec.Code != http.StatusCreated || !strings.Contains(rec.Body.String(), "vp-1") {
		t.Fatalf("create voice = %d %s", rec.Code, rec.Body.String())
	}
	rec = call(t, h, http.MethodGet, "/v1/voices/profiles/vp-1", admin, nil)
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"versions":[]`) {
		t.Fatalf("get voice = %d %s", rec.Code, rec.Body.String())
	}

	rec = call(t, h, http.MethodPost, "/v1/users", admin, map[string]any{
		"username": "voice-student", "password": "student123", "roles": []string{"student"},
	})
	if rec.Code != http.StatusOK && rec.Code != http.StatusCreated {
		t.Fatalf("create student = %d %s", rec.Code, rec.Body.String())
	}
	student := loginToken(t, h, "voice-student", "student123")
	rec = call(t, h, http.MethodGet, "/v1/voices/profiles", student, nil)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("student voice management = %d %s", rec.Code, rec.Body.String())
	}
	if len(paths) != 2 {
		t.Fatalf("upstream paths = %v", paths)
	}
}
