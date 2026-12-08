package speech

import (
	"context"
	"errors"
	"sort"
	"sync"
	"time"
)

var ErrVoiceNotFound = errors.New("voice record not found")
var ErrVoiceDuplicate = errors.New("voice record already exists")

type VoiceStore interface {
	CreateProfile(ctx context.Context, profile VoiceProfile) (VoiceProfile, error)
	GetProfile(ctx context.Context, tenantID, id string) (VoiceProfile, error)
	ListProfiles(ctx context.Context, tenantID string) ([]VoiceProfile, error)
	UpdateAuthorization(
		ctx context.Context, tenantID, id string, authorization VoiceAuthorization,
		updatedAt time.Time,
	) (VoiceProfile, error)
	SetProfileState(
		ctx context.Context, tenantID, id, state string, updatedAt time.Time,
	) (VoiceProfile, error)

	CreateGrant(ctx context.Context, grant ProductGrant) (ProductGrant, error)
	ListGrants(ctx context.Context, tenantID, profileID string) ([]ProductGrant, error)
	DeleteGrant(ctx context.Context, tenantID, profileID, grantID string) error

	CreateVersion(ctx context.Context, version VoiceModelVersion) (VoiceModelVersion, error)
	GetVersion(ctx context.Context, tenantID, profileID, id string) (VoiceModelVersion, error)
	ListVersions(ctx context.Context, tenantID, profileID string) ([]VoiceModelVersion, error)
	PublishVersion(ctx context.Context, tenantID, profileID, id, actor string) (VoiceModelVersion, error)

	CreateTrainingJob(ctx context.Context, job TrainingJob) (TrainingJob, error)
	GetTrainingJob(ctx context.Context, tenantID, id string) (TrainingJob, error)
	ListTrainingJobs(
		ctx context.Context, tenantID, profileID string,
	) ([]TrainingJob, error)
	UpdateTrainingJob(ctx context.Context, job TrainingJob) (TrainingJob, error)

	RecordAudit(ctx context.Context, event VoiceAuditEvent) error
	ListAudit(ctx context.Context, tenantID, profileID string, limit int) ([]VoiceAuditEvent, error)
	Close() error
}

type MemoryVoiceStore struct {
	mu       sync.RWMutex
	profiles map[string]VoiceProfile
	grants   map[string][]ProductGrant
	versions map[string][]VoiceModelVersion
	jobs     map[string]TrainingJob
	audit    []VoiceAuditEvent
}

func NewMemoryVoiceStore() *MemoryVoiceStore {
	return &MemoryVoiceStore{
		profiles: map[string]VoiceProfile{},
		grants:   map[string][]ProductGrant{},
		versions: map[string][]VoiceModelVersion{},
		jobs:     map[string]TrainingJob{},
	}
}

func voiceProfileKey(tenantID, id string) string { return tenantID + "\x00" + id }

func (s *MemoryVoiceStore) CreateProfile(_ context.Context, profile VoiceProfile) (VoiceProfile, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	key := voiceProfileKey(profile.TenantID, profile.ID)
	if _, ok := s.profiles[key]; ok {
		return VoiceProfile{}, errors.New("voice profile already exists")
	}
	s.profiles[key] = cloneProfile(profile)
	return profile, nil
}

func (s *MemoryVoiceStore) GetProfile(_ context.Context, tenantID, id string) (VoiceProfile, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	profile, ok := s.profiles[voiceProfileKey(tenantID, id)]
	if !ok {
		return VoiceProfile{}, ErrVoiceNotFound
	}
	return cloneProfile(profile), nil
}

func (s *MemoryVoiceStore) ListProfiles(_ context.Context, tenantID string) ([]VoiceProfile, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]VoiceProfile, 0)
	for _, profile := range s.profiles {
		if profile.TenantID == tenantID {
			out = append(out, cloneProfile(profile))
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].CreatedAt.After(out[j].CreatedAt) })
	return out, nil
}

func (s *MemoryVoiceStore) UpdateAuthorization(
	_ context.Context, tenantID, id string, authorization VoiceAuthorization,
	updatedAt time.Time,
) (VoiceProfile, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	key := voiceProfileKey(tenantID, id)
	profile, ok := s.profiles[key]
	if !ok {
		return VoiceProfile{}, ErrVoiceNotFound
	}
	profile.Authorization = authorization
	profile.UpdatedAt = updatedAt
	s.profiles[key] = cloneProfile(profile)
	return cloneProfile(profile), nil
}

func (s *MemoryVoiceStore) SetProfileState(
	_ context.Context, tenantID, id, state string, updatedAt time.Time,
) (VoiceProfile, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	key := voiceProfileKey(tenantID, id)
	profile, ok := s.profiles[key]
	if !ok {
		return VoiceProfile{}, ErrVoiceNotFound
	}
	profile.State = state
	profile.UpdatedAt = updatedAt
	s.profiles[key] = cloneProfile(profile)
	return cloneProfile(profile), nil
}

func (s *MemoryVoiceStore) CreateGrant(_ context.Context, grant ProductGrant) (ProductGrant, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	key := voiceProfileKey(grant.TenantID, grant.ProfileID)
	s.grants[key] = append(s.grants[key], cloneGrant(grant))
	return grant, nil
}

func (s *MemoryVoiceStore) ListGrants(_ context.Context, tenantID, profileID string) ([]ProductGrant, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	items := s.grants[voiceProfileKey(tenantID, profileID)]
	out := make([]ProductGrant, len(items))
	for i := range items {
		out[i] = cloneGrant(items[i])
	}
	return out, nil
}

func (s *MemoryVoiceStore) DeleteGrant(
	_ context.Context, tenantID, profileID, grantID string,
) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	key := voiceProfileKey(tenantID, profileID)
	items := s.grants[key]
	for index, grant := range items {
		if grant.ID != grantID {
			continue
		}
		s.grants[key] = append(items[:index:index], items[index+1:]...)
		return nil
	}
	return ErrVoiceNotFound
}

func (s *MemoryVoiceStore) CreateVersion(_ context.Context, version VoiceModelVersion) (VoiceModelVersion, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	key := voiceProfileKey(version.TenantID, version.ProfileID)
	if version.Version <= 0 {
		for _, existing := range s.versions[key] {
			if existing.Version >= version.Version {
				version.Version = existing.Version + 1
			}
		}
	}
	if version.Version == 0 {
		version.Version = 1
	}
	s.versions[key] = append(s.versions[key], cloneVersion(version))
	return version, nil
}

func (s *MemoryVoiceStore) GetVersion(_ context.Context, tenantID, profileID, id string) (VoiceModelVersion, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	for _, version := range s.versions[voiceProfileKey(tenantID, profileID)] {
		if version.ID == id {
			return cloneVersion(version), nil
		}
	}
	return VoiceModelVersion{}, ErrVoiceNotFound
}

func (s *MemoryVoiceStore) ListVersions(_ context.Context, tenantID, profileID string) ([]VoiceModelVersion, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	items := s.versions[voiceProfileKey(tenantID, profileID)]
	out := make([]VoiceModelVersion, len(items))
	for i := range items {
		out[i] = cloneVersion(items[i])
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Version > out[j].Version })
	return out, nil
}

func (s *MemoryVoiceStore) PublishVersion(
	_ context.Context, tenantID, profileID, id, actor string,
) (VoiceModelVersion, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	items := s.versions[voiceProfileKey(tenantID, profileID)]
	var selected *VoiceModelVersion
	for i := range items {
		if items[i].ID == id {
			selected = &items[i]
			break
		}
	}
	if selected == nil {
		return VoiceModelVersion{}, ErrVoiceNotFound
	}
	if selected.Status != VoiceModelReady {
		return VoiceModelVersion{}, voiceStateError("only ready model versions can be published")
	}
	now := timeNowUTC()
	for i := range items {
		if items[i].Status == VoiceModelPublished {
			items[i].Status = VoiceModelRetired
		}
	}
	selected.Status = VoiceModelPublished
	selected.PublishedAt = &now
	selected.PublishedBy = actor
	s.versions[voiceProfileKey(tenantID, profileID)] = items
	return cloneVersion(*selected), nil
}

func (s *MemoryVoiceStore) CreateTrainingJob(_ context.Context, job TrainingJob) (TrainingJob, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if job.IdempotencyKey != "" {
		for _, existing := range s.jobs {
			if existing.TenantID == job.TenantID &&
				existing.ProfileID == job.ProfileID &&
				existing.IdempotencyKey == job.IdempotencyKey {
				return TrainingJob{}, ErrVoiceDuplicate
			}
		}
	}
	s.jobs[voiceProfileKey(job.TenantID, job.ID)] = cloneJob(job)
	return job, nil
}

func (s *MemoryVoiceStore) GetTrainingJob(_ context.Context, tenantID, id string) (TrainingJob, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	job, ok := s.jobs[voiceProfileKey(tenantID, id)]
	if !ok {
		return TrainingJob{}, ErrVoiceNotFound
	}
	return cloneJob(job), nil
}

func (s *MemoryVoiceStore) ListTrainingJobs(
	_ context.Context, tenantID, profileID string,
) ([]TrainingJob, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]TrainingJob, 0)
	for _, job := range s.jobs {
		if job.TenantID != tenantID || (profileID != "" && job.ProfileID != profileID) {
			continue
		}
		out = append(out, cloneJob(job))
	}
	sort.Slice(out, func(i, j int) bool { return out[i].CreatedAt.After(out[j].CreatedAt) })
	return out, nil
}

func (s *MemoryVoiceStore) UpdateTrainingJob(_ context.Context, job TrainingJob) (TrainingJob, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	key := voiceProfileKey(job.TenantID, job.ID)
	if _, ok := s.jobs[key]; !ok {
		return TrainingJob{}, ErrVoiceNotFound
	}
	job.UpdatedAt = timeNowUTC()
	s.jobs[key] = cloneJob(job)
	return job, nil
}

func (s *MemoryVoiceStore) RecordAudit(_ context.Context, event VoiceAuditEvent) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.audit = append(s.audit, cloneAudit(event))
	return nil
}

func (s *MemoryVoiceStore) ListAudit(
	_ context.Context, tenantID, profileID string, limit int,
) ([]VoiceAuditEvent, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	if limit <= 0 || limit > 500 {
		limit = 100
	}
	out := make([]VoiceAuditEvent, 0, limit)
	for i := len(s.audit) - 1; i >= 0; i-- {
		event := s.audit[i]
		if event.TenantID != tenantID || (profileID != "" && event.ProfileID != profileID) {
			continue
		}
		out = append(out, cloneAudit(event))
		if len(out) == limit {
			break
		}
	}
	return out, nil
}

func (s *MemoryVoiceStore) Close() error { return nil }

func cloneProfile(in VoiceProfile) VoiceProfile {
	out := in
	if in.Authorization.ExpiresAt != nil {
		expires := *in.Authorization.ExpiresAt
		out.Authorization.ExpiresAt = &expires
	}
	return out
}

func cloneGrant(in ProductGrant) ProductGrant {
	out := in
	out.Permissions = append([]string(nil), in.Permissions...)
	if in.ExpiresAt != nil {
		expires := *in.ExpiresAt
		out.ExpiresAt = &expires
	}
	return out
}

func cloneVersion(in VoiceModelVersion) VoiceModelVersion {
	out := in
	out.Quality = cloneMap(in.Quality)
	out.Metadata = cloneMap(in.Metadata)
	if in.PublishedAt != nil {
		published := *in.PublishedAt
		out.PublishedAt = &published
	}
	return out
}

func cloneJob(in TrainingJob) TrainingJob {
	out := in
	out.Config = cloneMap(in.Config)
	out.Metrics = cloneMap(in.Metrics)
	if in.StartedAt != nil {
		started := *in.StartedAt
		out.StartedAt = &started
	}
	if in.FinishedAt != nil {
		finished := *in.FinishedAt
		out.FinishedAt = &finished
	}
	return out
}

func cloneAudit(in VoiceAuditEvent) VoiceAuditEvent {
	out := in
	out.Metadata = cloneMap(in.Metadata)
	return out
}

func cloneMap(in map[string]any) map[string]any {
	if in == nil {
		return nil
	}
	out := make(map[string]any, len(in))
	for key, value := range in {
		out[key] = value
	}
	return out
}

func voiceStateError(message string) *Error {
	return VoiceProfileError(CodeVoiceInvalidState, message)
}

var timeNowUTC = func() time.Time { return time.Now().UTC() }
