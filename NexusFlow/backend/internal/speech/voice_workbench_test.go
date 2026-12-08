package speech

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"testing"

	"github.com/nexusflow/nexusflow/backend/internal/asset"
)

func TestVoiceWorkbenchArchiveRollbackAndTrainingLog(t *testing.T) {
	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: []byte("RIFF\x00\x00\x00\x00WAVEshared"),
	})
	service.trainer = &fakeTrainer{}
	profile, _, version, _ := createVoiceFixture(t, service)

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
		t.Fatalf("decode training job: %v", err)
	}
	created.Job.Status = TrainingRunning
	created.Job.Progress = 42
	created.Job.UpdatedAt = timeNowUTC()
	if _, err := service.voices.UpdateTrainingJob(context.Background(), created.Job); err != nil {
		t.Fatalf("update training fixture: %v", err)
	}
	rec = voiceCall(
		t, service, http.MethodGet,
		"/v1/voices/training-jobs?profile_id="+profile.ID, "t1", "",
	)
	if rec.Code != http.StatusOK ||
		!bytes.Contains(rec.Body.Bytes(), []byte(created.Job.ID)) {
		t.Fatalf("list training = %d %s", rec.Code, rec.Body.String())
	}
	rec = voiceCall(
		t, service, http.MethodGet,
		"/v1/voices/training-jobs/"+created.Job.ID+"/log", "t1", "",
	)
	if rec.Code != http.StatusOK ||
		!bytes.Contains(rec.Body.Bytes(), []byte("rvc")) ||
		!bytes.Contains(rec.Body.Bytes(), []byte("running")) {
		t.Fatalf("training log = %d %s", rec.Code, rec.Body.String())
	}

	rec = voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/versions/"+version.ID+"/rollback",
		"t1", `{"reason":"restore accepted voice"}`,
	)
	if rec.Code != http.StatusOK {
		t.Fatalf("rollback = %d %s", rec.Code, rec.Body.String())
	}
	var rolledBack struct {
		Version VoiceModelVersion `json:"version"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &rolledBack); err != nil {
		t.Fatalf("decode rollback: %v", err)
	}
	if rolledBack.Version.Version != 2 ||
		rolledBack.Version.Status != VoiceModelPublished ||
		rolledBack.Version.ID == version.ID {
		t.Fatalf("rollback version = %+v", rolledBack.Version)
	}

	rec = voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/archive", "t1",
		`{"reason":"retire the legacy voice"}`,
	)
	if rec.Code != http.StatusOK ||
		!bytes.Contains(rec.Body.Bytes(), []byte(`"state":"archived"`)) ||
		!bytes.Contains(rec.Body.Bytes(), []byte(`"grant_ids"`)) ||
		!bytes.Contains(rec.Body.Bytes(), []byte(`"model_version_ids"`)) {
		t.Fatalf("archive = %d %s", rec.Code, rec.Body.String())
	}
	archived, err := service.voices.GetProfile(context.Background(), "t1", profile.ID)
	if err != nil || archived.State != VoiceProfileArchived {
		t.Fatalf("archived profile = %+v err=%v", archived, err)
	}

	rec = voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/restore", "t1", `{}`,
	)
	if rec.Code != http.StatusOK {
		t.Fatalf("restore = %d %s", rec.Code, rec.Body.String())
	}
	restored, err := service.voices.GetProfile(context.Background(), "t1", profile.ID)
	if err != nil || restored.State != VoiceProfileActive {
		t.Fatalf("restored profile = %+v err=%v", restored, err)
	}
	audit, err := service.voices.ListAudit(context.Background(), "t1", profile.ID, 100)
	if err != nil {
		t.Fatalf("list audit: %v", err)
	}
	actions := map[string]bool{}
	for _, event := range audit {
		actions[event.Action] = true
	}
	for _, action := range []string{
		"voice.version.rollback", "voice.profile.archive", "voice.profile.restore",
	} {
		if !actions[action] {
			t.Fatalf("missing audit action %s in %+v", action, audit)
		}
	}
}

func TestVoiceWorkbenchArtifactsAndCapabilitySchema(t *testing.T) {
	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: []byte("RIFF\x00\x00\x00\x00WAVEshared"),
	})
	profile, _, _, _ := createVoiceFixture(t, service)

	rec := voiceCall(
		t, service, http.MethodGet, "/v1/voices/capabilities", "t1", "",
	)
	if rec.Code != http.StatusOK ||
		!bytes.Contains(rec.Body.Bytes(), []byte(`"default_engine":"voxcpm2"`)) ||
		!bytes.Contains(rec.Body.Bytes(), []byte(`"parameters"`)) {
		t.Fatalf("capabilities = %d %s", rec.Code, rec.Body.String())
	}

	artifact, err := asset.CreateArtifact(
		context.Background(), service.assets, service.objects, asset.Asset{
			TenantID: "t1", OwnerID: "voice-admin", Kind: asset.KindVoiceModelArtifact,
			FileName: "voice.zip", ContentType: "application/zip",
		}, strings.NewReader("trained model bytes"), int64(len("trained model bytes")),
	)
	if err != nil {
		t.Fatalf("create artifact: %v", err)
	}
	body, _ := json.Marshal(CreateVoiceModelRequest{
		Engine: VoiceEngineVoxCPM2, Mode: VoiceModeImported,
		ArtifactAssetID: artifact.ID, Status: VoiceModelReady,
		Metadata: map[string]any{"source": "training-upload"},
	})
	rec = voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/versions", "t1", string(body),
	)
	if rec.Code != http.StatusCreated {
		t.Fatalf("create imported version = %d %s", rec.Code, rec.Body.String())
	}
	rec = voiceCall(
		t, service, http.MethodGet,
		"/v1/voices/artifacts?profile_id="+profile.ID, "t1", "",
	)
	if rec.Code != http.StatusOK ||
		!bytes.Contains(rec.Body.Bytes(), []byte(artifact.ID)) ||
		!bytes.Contains(rec.Body.Bytes(), []byte(`"completeness":"complete"`)) ||
		!bytes.Contains(rec.Body.Bytes(), []byte(artifact.SHA256)) {
		t.Fatalf("list artifacts = %d %s", rec.Code, rec.Body.String())
	}
}

func TestVoiceWorkbenchRevokesProductGrant(t *testing.T) {
	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: []byte("RIFF\x00\x00\x00\x00WAVEshared"),
	})
	profile, grant, _, _ := createVoiceFixture(t, service)

	rec := voiceCall(
		t, service, http.MethodDelete,
		"/v1/voices/profiles/"+profile.ID+"/grants/"+grant.ID, "t1", "",
	)
	if rec.Code != http.StatusNoContent {
		t.Fatalf("revoke grant = %d %s", rec.Code, rec.Body.String())
	}
	grants, err := service.voices.ListGrants(context.Background(), "t1", profile.ID)
	if err != nil {
		t.Fatalf("list grants: %v", err)
	}
	if len(grants) != 0 {
		t.Fatalf("grants after revoke = %+v", grants)
	}
	audit, err := service.voices.ListAudit(context.Background(), "t1", profile.ID, 20)
	if err != nil || len(audit) == 0 || audit[0].Action != "voice.grant.revoke" {
		t.Fatalf("revoke audit = %+v err=%v", audit, err)
	}
}

func TestVoiceWorkbenchListsOnlyAuthorizedSanitizedVoices(t *testing.T) {
	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: []byte("RIFF\x00\x00\x00\x00WAVEshared"),
	})
	profile, _, _, _ := createVoiceFixture(t, service)

	rec := voiceCall(
		t, service, http.MethodGet,
		"/v1/voices/available?product_id=code_learning&account_id=account-1&persona_id=persona-1&project_id=project-1",
		"t1", "",
	)
	if rec.Code != http.StatusOK ||
		!bytes.Contains(rec.Body.Bytes(), []byte(profile.ID)) ||
		bytes.Contains(rec.Body.Bytes(), []byte("reference_asset_id")) ||
		bytes.Contains(rec.Body.Bytes(), []byte(profile.Authorization.Source)) {
		t.Fatalf("authorized voices = %d %s", rec.Code, rec.Body.String())
	}
	rec = voiceCall(
		t, service, http.MethodGet,
		"/v1/voices/available?product_id=not_authorized&account_id=account-1&persona_id=persona-1&project_id=project-1",
		"t1", "",
	)
	if rec.Code != http.StatusOK || !bytes.Contains(rec.Body.Bytes(), []byte(`"voices":[]`)) {
		t.Fatalf("unauthorized voices = %d %s", rec.Code, rec.Body.String())
	}
}
