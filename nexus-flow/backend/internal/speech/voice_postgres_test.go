package speech

import (
	"context"
	"errors"
	"os"
	"testing"
	"time"

	"github.com/google/uuid"
)

func TestPostgresVoiceStoreLifecycle(t *testing.T) {
	dsn := os.Getenv("VOICE_TEST_DATABASE_URL")
	if dsn == "" {
		if os.Getenv("REQUIRE_VOICE_POSTGRES_TESTS") == "1" {
			t.Fatal("VOICE_TEST_DATABASE_URL is required")
		}
		t.Skip("VOICE_TEST_DATABASE_URL is not set")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	store, err := NewPostgresVoiceStore(ctx, dsn)
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	defer store.Close()

	tenantID := "pg-" + uuid.NewString()
	now := time.Now().UTC().Truncate(time.Microsecond)
	profile, err := store.CreateProfile(ctx, VoiceProfile{
		ID: uuid.NewString(), TenantID: tenantID, OwnerID: "owner-1",
		AccountID: "account-1", PersonaID: "persona-1", ProjectID: "project-1",
		Name: "PostgreSQL voice", ReferenceAssetID: "reference-1",
		ReferenceContentType: "audio/wav",
		ReferenceSHA256:      "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
		ReferenceDurationMS:  5000, ReferenceSource: "recorded consent",
		Authorization: VoiceAuthorization{
			Status: VoiceAuthorizationVerified, Source: "signed release",
		},
		State: VoiceProfileActive, CreatedAt: now, UpdatedAt: now,
	})
	if err != nil {
		t.Fatalf("create profile: %v", err)
	}
	grant, err := store.CreateGrant(ctx, ProductGrant{
		ID: uuid.NewString(), TenantID: tenantID, ProfileID: profile.ID,
		ProductID: "code_learning", Scope: VoiceScope{
			AccountID: "account-1", PersonaID: "persona-1", ProjectID: "project-1",
		},
		Permissions: []string{VoicePermissionPreview, VoicePermissionInference},
		CreatedBy:   "owner-1", CreatedAt: now,
	})
	if err != nil {
		t.Fatalf("create grant: %v", err)
	}
	version, err := store.CreateVersion(ctx, VoiceModelVersion{
		ID: uuid.NewString(), TenantID: tenantID, ProfileID: profile.ID,
		Engine: VoiceEngineVoxCPM2, Mode: VoiceModeZeroShot,
		Status: VoiceModelReady, CreatedBy: "owner-1", CreatedAt: now,
	})
	if err != nil {
		t.Fatalf("create version: %v", err)
	}
	published, err := store.PublishVersion(
		ctx, tenantID, profile.ID, version.ID, "admin-1",
	)
	if err != nil {
		t.Fatalf("publish version: %v", err)
	}
	if published.Status != VoiceModelPublished || published.PublishedAt == nil {
		t.Fatalf("published version = %+v", published)
	}
	grants, err := store.ListGrants(ctx, tenantID, profile.ID)
	if err != nil || len(grants) != 1 || grants[0].ID != grant.ID {
		t.Fatalf("grants = %+v, err=%v", grants, err)
	}
	if !grants[0].Matches(
		tenantID, "code_learning", VoiceScope{
			AccountID: "account-1", PersonaID: "persona-1", ProjectID: "project-1",
		}, VoicePermissionInference, now.Add(time.Minute),
	) {
		t.Fatal("persisted grant did not authorize inference")
	}
	training, err := store.CreateTrainingJob(ctx, TrainingJob{
		ID: uuid.NewString(), TenantID: tenantID, ProfileID: profile.ID,
		Engine: VoiceEngineVoxCPM2, Executor: "voxcpm2_lora",
		IdempotencyKey: "postgres-training-idem-1", Status: TrainingQueued,
		Config:    map[string]any{"steps": float64(1)},
		CreatedBy: "owner-1", CreatedAt: now, UpdatedAt: now,
	})
	if err != nil {
		t.Fatalf("create training job: %v", err)
	}
	storedTraining, err := store.GetTrainingJob(ctx, tenantID, training.ID)
	if err != nil || storedTraining.IdempotencyKey != "postgres-training-idem-1" {
		t.Fatalf("stored training = %+v, err=%v", storedTraining, err)
	}
	_, err = store.CreateTrainingJob(ctx, TrainingJob{
		ID: uuid.NewString(), TenantID: tenantID, ProfileID: profile.ID,
		Engine: VoiceEngineVoxCPM2, Executor: "voxcpm2_lora",
		IdempotencyKey: "postgres-training-idem-1", Status: TrainingQueued,
		CreatedBy: "owner-1", CreatedAt: now, UpdatedAt: now,
	})
	if !errors.Is(err, ErrVoiceDuplicate) {
		t.Fatalf("duplicate training error = %v", err)
	}
	event := VoiceAuditEvent{
		ID: uuid.NewString(), TenantID: tenantID, ProfileID: profile.ID,
		ModelVersionID: version.ID, ProductID: "code_learning",
		Action: "voice.tts.inference", ActorID: "owner-1", TraceID: "trace-pg",
		Decision: "allow", Metadata: map[string]any{
			"reference_asset_id": "reference-1",
			"output_asset_id":    "output-1",
		},
		CreatedAt: now,
	}
	if err := store.RecordAudit(ctx, event); err != nil {
		t.Fatalf("record audit: %v", err)
	}
	events, err := store.ListAudit(ctx, tenantID, profile.ID, 10)
	if err != nil || len(events) != 1 {
		t.Fatalf("audit = %+v, err=%v", events, err)
	}
	if events[0].TraceID != "trace-pg" ||
		events[0].Metadata["reference_asset_id"] != "reference-1" {
		t.Fatalf("audit event = %+v", events[0])
	}

	job, err := store.CreateTrainingJob(ctx, TrainingJob{
		ID: uuid.NewString(), TenantID: tenantID, ProfileID: profile.ID,
		Engine: VoiceEngineVoxCPM2, Executor: "local_gpu", Status: TrainingQueued,
		Config: map[string]any{"steps": 10}, CreatedBy: "owner-1",
		CreatedAt: now.Add(time.Second), UpdatedAt: now.Add(time.Second),
	})
	if err != nil {
		t.Fatalf("create training job: %v", err)
	}
	jobs, err := store.ListTrainingJobs(ctx, tenantID, profile.ID)
	if err != nil || len(jobs) != 2 {
		t.Fatalf("training jobs = %+v, err=%v", jobs, err)
	}
	if jobs[0].ID != job.ID || jobs[1].ID != training.ID {
		t.Fatalf("training job order = %+v", jobs)
	}
	if jobs[0].IdempotencyKey != "" ||
		jobs[1].IdempotencyKey != "postgres-training-idem-1" {
		t.Fatalf("training job idempotency keys = %+v", jobs)
	}
	otherTenantJobs, err := store.ListTrainingJobs(
		ctx, "pg-other-"+uuid.NewString(), profile.ID,
	)
	if err != nil || len(otherTenantJobs) != 0 {
		t.Fatalf("other tenant training jobs = %+v, err=%v", otherTenantJobs, err)
	}
	otherProfileJobs, err := store.ListTrainingJobs(
		ctx, tenantID, "profile-other-"+uuid.NewString(),
	)
	if err != nil || len(otherProfileJobs) != 0 {
		t.Fatalf("other profile training jobs = %+v, err=%v", otherProfileJobs, err)
	}
	archived, err := store.SetProfileState(
		ctx, tenantID, profile.ID, VoiceProfileArchived, now.Add(time.Minute),
	)
	if err != nil || archived.State != VoiceProfileArchived {
		t.Fatalf("archive profile = %+v, err=%v", archived, err)
	}
	restored, err := store.SetProfileState(
		ctx, tenantID, profile.ID, VoiceProfileActive, now.Add(2*time.Minute),
	)
	if err != nil || restored.State != VoiceProfileActive {
		t.Fatalf("restore profile = %+v, err=%v", restored, err)
	}
	if err := store.DeleteGrant(ctx, tenantID, profile.ID, grant.ID); err != nil {
		t.Fatalf("delete grant: %v", err)
	}
	grants, err = store.ListGrants(ctx, tenantID, profile.ID)
	if err != nil || len(grants) != 0 {
		t.Fatalf("grants after delete = %+v, err=%v", grants, err)
	}
}
