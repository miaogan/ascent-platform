package speech

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

type fakeTrainer struct {
	startErr error
	status   RemoteTrainingStatus
	started  int
}

func (f *fakeTrainer) Start(context.Context, TrainingJob) error {
	f.started++
	return f.startErr
}

func (f *fakeTrainer) Status(context.Context, string) (RemoteTrainingStatus, error) {
	return f.status, nil
}

func (f *fakeTrainer) Artifact(context.Context, string) (io.ReadCloser, int64, error) {
	return io.NopCloser(bytes.NewReader(nil)), 0, nil
}

func TestVoiceTrainingDispatchFailureIsPersistedAndExplicit(t *testing.T) {
	trainer := &fakeTrainer{
		startErr: VoiceProfileError(
			CodeVoiceEngineUnavailable, "training worker is offline",
		),
	}
	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: voiceReferenceWAV(750),
	})
	service.trainer = trainer
	profile, _, _, _ := createVoiceFixture(t, service)

	rec := voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/training-jobs", "t1",
		`{"engine":"rvc","executor":"local_gpu","config":{"epochs":2}}`,
	)
	if rec.Code != http.StatusCreated ||
		!bytes.Contains(rec.Body.Bytes(), []byte(CodeVoiceEngineUnavailable)) ||
		!bytes.Contains(rec.Body.Bytes(), []byte(`"status":"failed"`)) {
		t.Fatalf("training dispatch = %d %s", rec.Code, rec.Body.String())
	}
	if trainer.started != 1 {
		t.Fatalf("trainer starts = %d", trainer.started)
	}
	events, err := service.voices.ListAudit(context.Background(), "t1", profile.ID, 100)
	if err != nil {
		t.Fatalf("list audit: %v", err)
	}
	for _, event := range events {
		if event.Action == "voice.training.update" && event.Decision == "deny" {
			return
		}
	}
	t.Fatalf("missing failed training audit event: %+v", events)
}

func TestVoiceTrainingDispatcherReceivesStableJob(t *testing.T) {
	var received map[string]any
	worker := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/training-jobs" {
			t.Errorf("path = %s", r.URL.Path)
		}
		var body map[string]any
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Errorf("decode body: %v", err)
		}
		received = body
		w.WriteHeader(http.StatusAccepted)
		_, _ = w.Write([]byte(`{"training_job":{"status":"queued"}}`))
	})
	server := httptest.NewServer(worker)
	defer server.Close()
	trainer := NewHTTPVoiceTrainer(server.URL, "worker-token", time.Second)

	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: voiceReferenceWAV(750),
	})
	service.trainer = &recordingTrainer{trainer: trainer}
	profile, _, _, _ := createVoiceFixture(t, service)
	rec := voiceCall(
		t, service, http.MethodPost,
		"/v1/voices/profiles/"+profile.ID+"/training-jobs", "t1",
		`{"engine":"rvc","executor":"local_gpu","config":{"epochs":2}}`,
	)
	if rec.Code != http.StatusCreated {
		t.Fatalf("training dispatch = %d %s", rec.Code, rec.Body.String())
	}
	config, _ := received["config"].(map[string]any)
	if received["job_id"] == "" || received["profile_id"] != profile.ID ||
		received["engine"] != VoiceEngineRVC || config["epochs"] != float64(2) {
		t.Fatalf("worker job = %+v", received)
	}
}

type recordingTrainer struct {
	trainer VoiceTrainer
}

type cancellableTrainer struct {
	fakeTrainer
	cancelled []string
}

func (f *cancellableTrainer) Cancel(_ context.Context, jobID string) error {
	f.cancelled = append(f.cancelled, jobID)
	return nil
}

func (r *recordingTrainer) Start(ctx context.Context, job TrainingJob) error {
	return r.trainer.Start(ctx, job)
}

func (r *recordingTrainer) Status(ctx context.Context, jobID string) (RemoteTrainingStatus, error) {
	return RemoteTrainingStatus{Status: TrainingRunning}, nil
}

func (r *recordingTrainer) Artifact(context.Context, string) (io.ReadCloser, int64, error) {
	return nil, 0, nil
}

func TestVoiceTrainingCancellationReachesWorker(t *testing.T) {
	service, _, _ := newSpeechTestService(t, &fakeProvider{
		audio: voiceReferenceWAV(750),
	})
	profile, _, _, _ := createVoiceFixture(t, service)
	trainer := &cancellableTrainer{}
	service.trainer = trainer
	now := time.Now().UTC()
	job, err := service.voices.CreateTrainingJob(context.Background(), TrainingJob{
		ID: "cancel-me", TenantID: "t1", ProfileID: profile.ID,
		Engine: VoiceEngineVoxCPM2, Executor: "voxcpm2_lora",
		Status: TrainingRunning, Progress: 20, CreatedBy: "voice-admin",
		CreatedAt: now, UpdatedAt: now, StartedAt: &now,
	})
	if err != nil {
		t.Fatalf("create job: %v", err)
	}
	rec := voiceCall(
		t, service, http.MethodPost, "/v1/voices/training-jobs/"+job.ID+"/cancel",
		"t1", "",
	)
	if rec.Code != http.StatusAccepted || len(trainer.cancelled) != 1 ||
		trainer.cancelled[0] != job.ID {
		t.Fatalf("cancel = %d %s, calls=%v", rec.Code, rec.Body.String(), trainer.cancelled)
	}
}
