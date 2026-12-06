package speech

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
)

func voiceCall(
	t *testing.T, service *Service, method, path, tenant, body string,
) *httptest.ResponseRecorder {
	t.Helper()
	req := httptest.NewRequest(method, path, bytes.NewBufferString(body))
	if body != "" {
		req.Header.Set("Content-Type", "application/json")
	}
	req.Header.Set("Authorization", "Bearer service-token")
	req.Header.Set("x-tenant-id", tenant)
	req.Header.Set("x-user-id", "voice-admin")
	req.Header.Set("x-trace-id", "voice-trace")
	rec := httptest.NewRecorder()
	service.Handler().ServeHTTP(rec, req)
	return rec
}

func createVoiceFixture(
	t *testing.T, service *Service,
) (VoiceProfile, ProductGrant, VoiceModelVersion, asset.Asset) {
	t.Helper()
	reference, err := asset.CreateAudio(
		context.Background(), service.assets, service.objects, asset.Asset{
			TenantID: "t1", OwnerID: "voice-admin", Kind: asset.KindAudioInput,
			FileName: "consented.wav", ContentType: "audio/wav",
		}, voiceReferenceWAV(750),
	)
	if err != nil {
		t.Fatalf("create reference: %v", err)
	}
	profileBody, _ := json.Marshal(CreateVoiceProfileRequest{
		Name: "Shared narrator", AccountID: "account-1", PersonaID: "persona-1",
		ProjectID: "project-1", ReferenceAssetID: reference.ID,
		ReferenceSource: "studio recording",
		Authorization: VoiceAuthorization{
			Status: VoiceAuthorizationVerified, Source: "signed release form",
		},
	})
	rec := voiceCall(t, service, http.MethodPost, "/v1/voices/profiles", "t1", string(profileBody))
	if rec.Code != http.StatusCreated {
		t.Fatalf("create profile = %d %s", rec.Code, rec.Body.String())
	}
	var profileEnvelope struct {
		Profile VoiceProfile `json:"profile"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &profileEnvelope); err != nil {
		t.Fatalf("decode profile: %v", err)
	}
	profile := profileEnvelope.Profile

	grantBody, _ := json.Marshal(CreateVoiceGrantRequest{
		ProductID: "code_learning", AccountID: "account-1",
		PersonaID: "persona-1", ProjectID: "project-1",
	})
	rec = voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/grants", "t1", string(grantBody),
	)
	if rec.Code != http.StatusCreated {
		t.Fatalf("create grant = %d %s", rec.Code, rec.Body.String())
	}
	var grantEnvelope struct {
		Grant ProductGrant `json:"grant"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &grantEnvelope); err != nil {
		t.Fatalf("decode grant: %v", err)
	}

	versionBody := `{"engine":"voxcpm2","mode":"zero_shot","status":"ready","quality":{"similarity":0.91}}`
	rec = voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/versions", "t1", versionBody,
	)
	if rec.Code != http.StatusCreated {
		t.Fatalf("create version = %d %s", rec.Code, rec.Body.String())
	}
	var versionEnvelope struct {
		Version VoiceModelVersion `json:"version"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &versionEnvelope); err != nil {
		t.Fatalf("decode version: %v", err)
	}
	version := versionEnvelope.Version
	rec = voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/versions/"+version.ID+"/publish",
		"t1", `{}`,
	)
	if rec.Code != http.StatusOK {
		t.Fatalf("publish version = %d %s", rec.Code, rec.Body.String())
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &versionEnvelope); err != nil {
		t.Fatalf("decode published version: %v", err)
	}
	return profile, grantEnvelope.Grant, versionEnvelope.Version, reference
}

func TestVoiceProfileRejectsUnusableReferenceAudio(t *testing.T) {
	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: []byte("RIFF\x00\x00\x00\x00WAVEshared"),
	})
	reference, err := asset.CreateAudio(
		context.Background(), service.assets, service.objects, asset.Asset{
			TenantID: "t1", OwnerID: "voice-admin", Kind: asset.KindAudioInput,
			FileName: "too-short.wav", ContentType: "audio/wav",
		}, voiceReferenceWAV(100),
	)
	if err != nil {
		t.Fatalf("create short reference: %v", err)
	}
	body, _ := json.Marshal(CreateVoiceProfileRequest{
		Name: "short", ReferenceAssetID: reference.ID, ReferenceSource: "test",
		Authorization: VoiceAuthorization{
			Status: VoiceAuthorizationVerified, Source: "test release",
		},
	})
	rec := voiceCall(t, service, http.MethodPost, "/v1/voices/profiles", "t1", string(body))
	if rec.Code != http.StatusBadRequest ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceInvalidReference)) {
		t.Fatalf("short reference = %d %s", rec.Code, rec.Body.String())
	}
}

func TestSharedVoiceCanBeUsedByTwoAuthorizedProducts(t *testing.T) {
	provider := &fakeProvider{audio: []byte("RIFF\x00\x00\x00\x00WAVEshared")}
	service, _, calls := newSpeechTestService(t, provider)
	profile, _, version, _ := createVoiceFixture(t, service)

	secondGrant, _ := json.Marshal(CreateVoiceGrantRequest{
		ProductID: "alt_cunningham", AccountID: "account-1",
		PersonaID: "persona-1", ProjectID: "project-1",
	})
	rec := voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/grants", "t1", string(secondGrant),
	)
	if rec.Code != http.StatusCreated {
		t.Fatalf("second grant = %d %s", rec.Code, rec.Body.String())
	}

	for _, productID := range []string{"code_learning", "alt_cunningham"} {
		body, _ := json.Marshal(TTSRequest{
			Text: "shared voice", VoiceProfileID: profile.ID,
			VoiceModelVersionID: version.ID, ProductID: productID,
			AccountID: "account-1", PersonaID: "persona-1", ProjectID: "project-1",
			Format: "wav",
		})
		rec := voiceCall(t, service, http.MethodPost, "/v1/tts", "t1", string(body))
		if rec.Code != http.StatusOK {
			t.Fatalf("%s tts = %d %s", productID, rec.Code, rec.Body.String())
		}
		var out TTSResponse
		if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
			t.Fatalf("decode %s tts: %v", productID, err)
		}
		if out.VoiceProfileID != profile.ID || out.VoiceModelVersionID != version.ID ||
			out.VoiceModelVersion != 1 {
			t.Fatalf("%s voice provenance = %+v", productID, out)
		}
	}

	records, _ := calls.Calls(context.Background(), capabilityFilterTTS())
	if len(records) != 2 {
		t.Fatalf("tts capability records = %d, want 2", len(records))
	}
	audit, err := service.voices.ListAudit(context.Background(), "t1", profile.ID, 20)
	if err != nil {
		t.Fatalf("list audit: %v", err)
	}
	allowed := 0
	for _, event := range audit {
		if event.Action == "voice.tts.inference" && event.Decision == "allow" {
			allowed++
		}
	}
	if allowed != 2 {
		t.Fatalf("allowed inference audit events = %d, want 2 (%+v)", allowed, audit)
	}
}

func TestSharedVoiceRejectsCrossTenantAndUnauthorizedProduct(t *testing.T) {
	provider := &fakeProvider{audio: []byte("RIFF\x00\x00\x00\x00WAVEshared")}
	service, _, _ := newSpeechTestService(t, provider)
	profile, _, version, _ := createVoiceFixture(t, service)

	body, _ := json.Marshal(TTSRequest{
		Text: "denied", VoiceProfileID: profile.ID, VoiceModelID: version.ID,
		ProductID: "code_learning", AccountID: "account-1",
		PersonaID: "persona-1", ProjectID: "project-1", Format: "wav",
	})
	rec := voiceCall(t, service, http.MethodPost, "/v1/tts", "other-tenant", string(body))
	if rec.Code != http.StatusNotFound ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceModelNotFound)) {
		t.Fatalf("cross-tenant tts = %d %s", rec.Code, rec.Body.String())
	}

	body, _ = json.Marshal(TTSRequest{
		Text: "denied", VoiceProfileID: profile.ID, VoiceModelID: version.ID,
		ProductID: "unapproved_product", AccountID: "account-1",
		PersonaID: "persona-1", ProjectID: "project-1", Format: "wav",
	})
	rec = voiceCall(t, service, http.MethodPost, "/v1/tts", "t1", string(body))
	if rec.Code != http.StatusForbidden ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceProductForbidden)) {
		t.Fatalf("unauthorized product tts = %d %s", rec.Code, rec.Body.String())
	}
}

func TestVoiceProfileScopeMatrix(t *testing.T) {
	provider := &fakeProvider{audio: []byte("RIFF\x00\x00\x00\x00WAVEshared")}
	service, _, _ := newSpeechTestService(t, provider)
	profile, _, version, _ := createVoiceFixture(t, service)

	type scopeCase struct {
		name      string
		accountID string
		personaID string
		projectID string
		allowed   bool
	}
	cases := []scopeCase{
		{name: "exact account", accountID: "account-1", allowed: false},
		{name: "exact persona", personaID: "persona-1", allowed: false},
		{name: "exact project", projectID: "project-1", allowed: false},
		{name: "account and persona", accountID: "account-1", personaID: "persona-1", allowed: false},
		{name: "different account", accountID: "account-2", personaID: "persona-1", projectID: "project-1"},
		{name: "different persona", accountID: "account-1", personaID: "persona-2", projectID: "project-1"},
		{name: "different project", accountID: "account-1", personaID: "persona-1", projectID: "project-2"},
		{name: "omitted account", personaID: "persona-1", projectID: "project-1"},
		{name: "omitted persona", accountID: "account-1", projectID: "project-1"},
		{name: "omitted project", accountID: "account-1", personaID: "persona-1"},
		{name: "full exact scope", accountID: "account-1", personaID: "persona-1", projectID: "project-1", allowed: true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			body, _ := json.Marshal(TTSRequest{
				Text: "scope matrix", VoiceProfileID: profile.ID,
				VoiceModelVersionID: version.ID, ProductID: "code_learning",
				AccountID: tc.accountID, PersonaID: tc.personaID, ProjectID: tc.projectID,
				Format: "wav",
			})
			rec := voiceCall(t, service, http.MethodPost, "/v1/tts", "t1", string(body))
			if tc.allowed {
				if rec.Code != http.StatusOK {
					t.Fatalf("allowed scope = %d %s", rec.Code, rec.Body.String())
				}
				return
			}
			if rec.Code != http.StatusForbidden ||
				!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceScopeForbidden)) {
				t.Fatalf("denied scope = %d %s", rec.Code, rec.Body.String())
			}
		})
	}
}

func TestTenantWideGrantStillRequiresProfileScope(t *testing.T) {
	provider := &fakeProvider{audio: []byte("RIFF\x00\x00\x00\x00WAVEshared")}
	service, _, _ := newSpeechTestService(t, provider)
	profile, _, version, _ := createVoiceFixture(t, service)

	tenantWideGrant, _ := json.Marshal(CreateVoiceGrantRequest{
		ProductID: "alt_cunningham",
	})
	rec := voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/grants", "t1", string(tenantWideGrant),
	)
	if rec.Code != http.StatusCreated {
		t.Fatalf("tenant-wide grant = %d %s", rec.Code, rec.Body.String())
	}

	for _, tt := range []struct {
		name      string
		accountID string
		personaID string
		projectID string
		code      int
	}{
		{name: "omitted profile scope", code: http.StatusForbidden},
		{name: "wrong profile scope", accountID: "account-1", personaID: "persona-2", projectID: "project-1", code: http.StatusForbidden},
		{name: "matching profile scope", accountID: "account-1", personaID: "persona-1", projectID: "project-1", code: http.StatusOK},
	} {
		t.Run(tt.name, func(t *testing.T) {
			body, _ := json.Marshal(TTSRequest{
				Text: "tenant-wide grant", VoiceProfileID: profile.ID,
				VoiceModelVersionID: version.ID, ProductID: "alt_cunningham",
				AccountID: tt.accountID, PersonaID: tt.personaID, ProjectID: tt.projectID,
				Format: "wav",
			})
			rec := voiceCall(t, service, http.MethodPost, "/v1/tts", "t1", string(body))
			if rec.Code != tt.code {
				t.Fatalf("tts = %d %s, want %d", rec.Code, rec.Body.String(), tt.code)
			}
			if tt.code == http.StatusForbidden &&
				!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceScopeForbidden)) {
				t.Fatalf("scope error = %s", rec.Body.String())
			}
		})
	}
}

func TestSharedVoicePreviewUsesPreviewGrant(t *testing.T) {
	provider := &fakeProvider{audio: []byte("RIFF\x00\x00\x00\x00WAVEshared")}
	service, _, _ := newSpeechTestService(t, provider)
	profile, _, version, _ := createVoiceFixture(t, service)

	body, _ := json.Marshal(TTSRequest{
		Text: "preview", VoiceProfileID: profile.ID, VoiceModelID: version.ID,
		ProductID: "code_learning", AccountID: "account-1",
		PersonaID: "persona-1", ProjectID: "project-1", Operation: "preview",
		Format: "wav",
	})
	rec := voiceCall(t, service, http.MethodPost, "/v1/tts", "t1", string(body))
	if rec.Code != http.StatusOK {
		t.Fatalf("preview tts = %d %s", rec.Code, rec.Body.String())
	}
	audit, _ := service.voices.ListAudit(context.Background(), "t1", profile.ID, 20)
	if len(audit) == 0 || audit[0].Action != "voice.tts.preview" {
		t.Fatalf("preview audit = %+v", audit)
	}
}

func TestSharedVoiceRejectsExpiredAuthorizationAndUnpublishedModel(t *testing.T) {
	provider := &fakeProvider{audio: []byte("RIFF\x00\x00\x00\x00WAVEshared")}
	service, _, _ := newSpeechTestService(t, provider)
	profile, _, version, _ := createVoiceFixture(t, service)

	expired := time.Now().Add(-time.Minute).UTC()
	authorizationBody, _ := json.Marshal(VoiceAuthorization{
		Status: VoiceAuthorizationVerified, Source: "release", ExpiresAt: &expired,
	})
	rec := voiceCall(
		t, service, http.MethodPut,
		"/v1/voices/profiles/"+profile.ID+"/authorization", "t1", string(authorizationBody),
	)
	if rec.Code != http.StatusOK {
		t.Fatalf("set expired authorization = %d %s", rec.Code, rec.Body.String())
	}
	body, _ := json.Marshal(TTSRequest{
		Text: "expired", VoiceProfileID: profile.ID, VoiceModelID: version.ID,
		ProductID: "code_learning", AccountID: "account-1",
		PersonaID: "persona-1", ProjectID: "project-1", Format: "wav",
	})
	rec = voiceCall(t, service, http.MethodPost, "/v1/tts", "t1", string(body))
	if rec.Code != http.StatusForbidden ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceAuthorizationExpired)) {
		t.Fatalf("expired authorization tts = %d %s", rec.Code, rec.Body.String())
	}

	authorizationBody, _ = json.Marshal(VoiceAuthorization{
		Status: VoiceAuthorizationRevoked, Source: "owner revoked",
	})
	rec = voiceCall(
		t, service, http.MethodPut,
		"/v1/voices/profiles/"+profile.ID+"/authorization", "t1", string(authorizationBody),
	)
	if rec.Code != http.StatusOK {
		t.Fatalf("revoke authorization = %d %s", rec.Code, rec.Body.String())
	}
	rec = voiceCall(t, service, http.MethodPost, "/v1/tts", "t1", string(body))
	if rec.Code != http.StatusForbidden ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceAuthorizationRevoked)) {
		t.Fatalf("revoked authorization tts = %d %s", rec.Code, rec.Body.String())
	}

	authorizationBody, _ = json.Marshal(VoiceAuthorization{
		Status: VoiceAuthorizationVerified, Source: "release",
	})
	rec = voiceCall(
		t, service, http.MethodPut,
		"/v1/voices/profiles/"+profile.ID+"/authorization", "t1", string(authorizationBody),
	)
	if rec.Code != http.StatusOK {
		t.Fatalf("restore authorization = %d %s", rec.Code, rec.Body.String())
	}
	version.Status = VoiceModelDraft
	items := service.voices.(*MemoryVoiceStore).versions[voiceProfileKey("t1", profile.ID)]
	for i := range items {
		if items[i].ID == version.ID {
			items[i].Status = VoiceModelDraft
		}
	}
	rec = voiceCall(t, service, http.MethodPost, "/v1/tts", "t1", string(body))
	if rec.Code != http.StatusConflict ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceModelNotPublished)) {
		t.Fatalf("unpublished model tts = %d %s", rec.Code, rec.Body.String())
	}
}

func TestVoiceTrainingLifecycleIsTraceable(t *testing.T) {
	provider := &fakeProvider{audio: []byte("RIFF\x00\x00\x00\x00WAVEshared")}
	service, _, _ := newSpeechTestService(t, provider)
	profile, _, _, _ := createVoiceFixture(t, service)

	rec := voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/training-jobs", "t1",
		`{"engine":"rvc","executor":"local_gpu","config":{"epochs":2}}`,
	)
	if rec.Code != http.StatusCreated {
		t.Fatalf("create training = %d %s", rec.Code, rec.Body.String())
	}
	var created struct {
		Job TrainingJob `json:"training_job"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &created); err != nil {
		t.Fatalf("decode training: %v", err)
	}
	if created.Job.Status != TrainingQueued {
		t.Fatalf("initial training = %+v", created.Job)
	}
	rec = voiceCall(
		t, service, http.MethodGet, "/v1/voices/training-jobs/"+created.Job.ID,
		"t1", "",
	)
	if rec.Code != http.StatusOK || !bytes.Contains(rec.Body.Bytes(), []byte(created.Job.ID)) {
		t.Fatalf("get training = %d %s", rec.Code, rec.Body.String())
	}

	for _, body := range []string{
		`{"status":"running","progress":10}`,
		`{"status":"succeeded","progress":100,"metrics":{"similarity":0.88}}`,
	} {
		rec = voiceCall(
			t, service, http.MethodPatch, "/v1/voices/training-jobs/"+created.Job.ID,
			"t1", body,
		)
		if rec.Code != http.StatusOK {
			t.Fatalf("update training = %d %s", rec.Code, rec.Body.String())
		}
	}
	job, err := service.voices.GetTrainingJob(context.Background(), "t1", created.Job.ID)
	if err != nil {
		t.Fatalf("get training: %v", err)
	}
	if job.Status != TrainingSucceeded || job.Progress != 100 || job.FinishedAt == nil ||
		job.Metrics["similarity"] != 0.88 {
		t.Fatalf("finished training = %+v", job)
	}
	audit, _ := service.voices.ListAudit(context.Background(), "t1", profile.ID, 20)
	updates := 0
	for _, event := range audit {
		if event.Action == "voice.training.update" {
			updates++
		}
	}
	if updates != 2 {
		t.Fatalf("training audit updates = %d, want 2", updates)
	}
}

func capabilityFilterTTS() capability.Filter {
	return capability.Filter{TenantID: "t1", Capability: capability.CapabilityTTS}
}

func voiceReferenceWAV(durationMS int) []byte {
	const sampleRate = 16000
	sampleCount := sampleRate * durationMS / 1000
	dataSize := sampleCount * 2
	var out bytes.Buffer
	out.WriteString("RIFF")
	_ = binary.Write(&out, binary.LittleEndian, uint32(36+dataSize))
	out.WriteString("WAVEfmt ")
	_ = binary.Write(&out, binary.LittleEndian, uint32(16))
	_ = binary.Write(&out, binary.LittleEndian, uint16(1))
	_ = binary.Write(&out, binary.LittleEndian, uint16(1))
	_ = binary.Write(&out, binary.LittleEndian, uint32(sampleRate))
	_ = binary.Write(&out, binary.LittleEndian, uint32(sampleRate*2))
	_ = binary.Write(&out, binary.LittleEndian, uint16(2))
	_ = binary.Write(&out, binary.LittleEndian, uint16(16))
	out.WriteString("data")
	_ = binary.Write(&out, binary.LittleEndian, uint32(dataSize))
	for range sampleCount {
		_ = binary.Write(&out, binary.LittleEndian, int16(1000))
	}
	return out.Bytes()
}
