package speech

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	_ "github.com/jackc/pgx/v5/stdlib"
	"github.com/nexusflow/nexusflow/backend/internal/platform/pgmigrate"
)

type PostgresVoiceStore struct {
	db *sql.DB
}

var voiceSchemaStatements = []string{
	`CREATE TABLE IF NOT EXISTS voice_profiles (
		id TEXT PRIMARY KEY,
		tenant_id TEXT NOT NULL,
		owner_id TEXT NOT NULL,
		account_id TEXT NOT NULL DEFAULT '',
		persona_id TEXT NOT NULL DEFAULT '',
		project_id TEXT NOT NULL DEFAULT '',
		name TEXT NOT NULL,
		description TEXT NOT NULL DEFAULT '',
		reference_asset_id TEXT NOT NULL,
		reference_content_type TEXT NOT NULL,
		reference_sha256 CHAR(64) NOT NULL,
		reference_duration_ms BIGINT NOT NULL DEFAULT 0,
		reference_source TEXT NOT NULL,
		authorization_status VARCHAR(32) NOT NULL,
		authorization_source TEXT NOT NULL,
		authorization_evidence_asset_id TEXT NOT NULL DEFAULT '',
		authorization_expires_at TIMESTAMPTZ,
		state VARCHAR(32) NOT NULL,
		created_at TIMESTAMPTZ NOT NULL,
		updated_at TIMESTAMPTZ NOT NULL,
		UNIQUE (tenant_id, id)
	)`,
	`CREATE INDEX IF NOT EXISTS voice_profiles_tenant_created_idx
		ON voice_profiles (tenant_id, created_at DESC)`,
	`CREATE TABLE IF NOT EXISTS voice_product_grants (
		id TEXT PRIMARY KEY,
		tenant_id TEXT NOT NULL,
		profile_id TEXT NOT NULL,
		product_id TEXT NOT NULL,
		account_id TEXT NOT NULL DEFAULT '',
		persona_id TEXT NOT NULL DEFAULT '',
		project_id TEXT NOT NULL DEFAULT '',
		permissions JSONB NOT NULL,
		expires_at TIMESTAMPTZ,
		created_by TEXT NOT NULL,
		created_at TIMESTAMPTZ NOT NULL,
		UNIQUE (tenant_id, id),
		FOREIGN KEY (tenant_id, profile_id) REFERENCES voice_profiles (tenant_id, id)
			ON DELETE CASCADE
	)`,
	`CREATE INDEX IF NOT EXISTS voice_product_grants_lookup_idx
		ON voice_product_grants (tenant_id, profile_id, product_id)`,
	`CREATE TABLE IF NOT EXISTS voice_model_versions (
		id TEXT PRIMARY KEY,
		tenant_id TEXT NOT NULL,
		profile_id TEXT NOT NULL,
		version INTEGER NOT NULL,
		engine VARCHAR(32) NOT NULL,
		mode VARCHAR(32) NOT NULL,
		artifact_asset_id TEXT NOT NULL DEFAULT '',
		training_job_id TEXT NOT NULL DEFAULT '',
		status VARCHAR(32) NOT NULL,
		quality JSONB NOT NULL DEFAULT '{}'::jsonb,
		metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
		created_by TEXT NOT NULL,
		created_at TIMESTAMPTZ NOT NULL,
		published_at TIMESTAMPTZ,
		published_by TEXT NOT NULL DEFAULT '',
		UNIQUE (tenant_id, id),
		UNIQUE (tenant_id, profile_id, version),
		FOREIGN KEY (tenant_id, profile_id) REFERENCES voice_profiles (tenant_id, id)
			ON DELETE CASCADE
	)`,
	`CREATE INDEX IF NOT EXISTS voice_model_versions_lookup_idx
		ON voice_model_versions (tenant_id, profile_id, version DESC)`,
	`CREATE TABLE IF NOT EXISTS voice_training_jobs (
		id TEXT PRIMARY KEY,
		tenant_id TEXT NOT NULL,
		profile_id TEXT NOT NULL,
		engine VARCHAR(32) NOT NULL,
		executor TEXT NOT NULL,
		idempotency_key TEXT NOT NULL DEFAULT '',
		status VARCHAR(32) NOT NULL,
		progress INTEGER NOT NULL,
		error_code TEXT NOT NULL DEFAULT '',
		error TEXT NOT NULL DEFAULT '',
		config JSONB NOT NULL DEFAULT '{}'::jsonb,
		metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
		created_by TEXT NOT NULL,
		created_at TIMESTAMPTZ NOT NULL,
		updated_at TIMESTAMPTZ NOT NULL,
		started_at TIMESTAMPTZ,
		finished_at TIMESTAMPTZ,
		UNIQUE (tenant_id, id),
		FOREIGN KEY (tenant_id, profile_id) REFERENCES voice_profiles (tenant_id, id)
			ON DELETE CASCADE
	)`,
	`CREATE INDEX IF NOT EXISTS voice_training_jobs_profile_idx
		ON voice_training_jobs (tenant_id, profile_id, created_at DESC)`,
	`ALTER TABLE voice_training_jobs
		ADD COLUMN IF NOT EXISTS idempotency_key TEXT NOT NULL DEFAULT ''`,
	`CREATE UNIQUE INDEX IF NOT EXISTS voice_training_jobs_idempotency_uidx
		ON voice_training_jobs (tenant_id, profile_id, idempotency_key)
		WHERE idempotency_key <> ''`,
	`CREATE TABLE IF NOT EXISTS voice_audit_events (
		id TEXT PRIMARY KEY,
		tenant_id TEXT NOT NULL,
		profile_id TEXT NOT NULL DEFAULT '',
		model_version_id TEXT NOT NULL DEFAULT '',
		product_id TEXT NOT NULL DEFAULT '',
		action TEXT NOT NULL,
		actor_id TEXT NOT NULL,
		trace_id TEXT NOT NULL DEFAULT '',
		decision VARCHAR(16) NOT NULL,
		error_code TEXT NOT NULL DEFAULT '',
		metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
		created_at TIMESTAMPTZ NOT NULL
	)`,
	`CREATE INDEX IF NOT EXISTS voice_audit_events_profile_idx
		ON voice_audit_events (tenant_id, profile_id, created_at DESC)`,
}

const voiceSchemaLockKey int64 = 0x4e465f564f4943 // "NF_VOIC"

func NewVoiceStore(driver, dsn string) (VoiceStore, error) {
	switch strings.ToLower(strings.TrimSpace(driver)) {
	case "", "memory":
		return NewMemoryVoiceStore(), nil
	case "postgres":
		return NewPostgresVoiceStore(context.Background(), dsn)
	default:
		return nil, fmt.Errorf("unsupported voice store driver: %s", driver)
	}
}

func NewPostgresVoiceStore(ctx context.Context, dsn string) (*PostgresVoiceStore, error) {
	if strings.TrimSpace(dsn) == "" {
		return nil, errors.New("voice: postgres DSN is empty")
	}
	db, err := sql.Open("pgx", dsn)
	if err != nil {
		return nil, fmt.Errorf("voice: open postgres: %w", err)
	}
	db.SetMaxOpenConns(10)
	db.SetMaxIdleConns(5)
	db.SetConnMaxLifetime(30 * time.Minute)
	if err := db.PingContext(ctx); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("voice: ping postgres: %w", err)
	}
	if err := pgmigrate.EnsureSchema(ctx, db, voiceSchemaLockKey, "voice", voiceSchemaStatements); err != nil {
		_ = db.Close()
		return nil, err
	}
	return &PostgresVoiceStore{db: db}, nil
}

func (s *PostgresVoiceStore) CreateProfile(ctx context.Context, p VoiceProfile) (VoiceProfile, error) {
	const statement = `INSERT INTO voice_profiles (
		id, tenant_id, owner_id, account_id, persona_id, project_id, name, description,
		reference_asset_id, reference_content_type, reference_sha256,
		reference_duration_ms, reference_source,
		authorization_status, authorization_source, authorization_evidence_asset_id,
		authorization_expires_at, state, created_at, updated_at
	) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20)`
	_, err := s.db.ExecContext(ctx, statement,
		p.ID, p.TenantID, p.OwnerID, p.AccountID, p.PersonaID, p.ProjectID,
		p.Name, p.Description, p.ReferenceAssetID, p.ReferenceContentType,
		p.ReferenceSHA256, p.ReferenceDurationMS, p.ReferenceSource, p.Authorization.Status,
		p.Authorization.Source, p.Authorization.EvidenceAssetID,
		p.Authorization.ExpiresAt, p.State, p.CreatedAt, p.UpdatedAt,
	)
	if err != nil {
		return VoiceProfile{}, fmt.Errorf("voice: insert profile: %w", err)
	}
	return p, nil
}

func (s *PostgresVoiceStore) GetProfile(ctx context.Context, tenantID, id string) (VoiceProfile, error) {
	const query = `SELECT id, tenant_id, owner_id, account_id, persona_id, project_id,
		name, description, reference_asset_id, reference_content_type, reference_sha256,
		reference_duration_ms, reference_source, authorization_status, authorization_source,
		authorization_evidence_asset_id, authorization_expires_at, state, created_at, updated_at
		FROM voice_profiles WHERE tenant_id=$1 AND id=$2`
	var p VoiceProfile
	err := s.db.QueryRowContext(ctx, query, tenantID, id).Scan(
		&p.ID, &p.TenantID, &p.OwnerID, &p.AccountID, &p.PersonaID, &p.ProjectID,
		&p.Name, &p.Description, &p.ReferenceAssetID, &p.ReferenceContentType,
		&p.ReferenceSHA256, &p.ReferenceDurationMS, &p.ReferenceSource, &p.Authorization.Status,
		&p.Authorization.Source, &p.Authorization.EvidenceAssetID,
		&p.Authorization.ExpiresAt, &p.State, &p.CreatedAt, &p.UpdatedAt,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return VoiceProfile{}, ErrVoiceNotFound
	}
	if err != nil {
		return VoiceProfile{}, fmt.Errorf("voice: get profile: %w", err)
	}
	return p, nil
}

func (s *PostgresVoiceStore) ListProfiles(ctx context.Context, tenantID string) ([]VoiceProfile, error) {
	const query = `SELECT id, tenant_id, owner_id, account_id, persona_id, project_id,
		name, description, reference_asset_id, reference_content_type, reference_sha256,
		reference_duration_ms, reference_source, authorization_status, authorization_source,
		authorization_evidence_asset_id, authorization_expires_at, state, created_at, updated_at
		FROM voice_profiles WHERE tenant_id=$1 ORDER BY created_at DESC`
	rows, err := s.db.QueryContext(ctx, query, tenantID)
	if err != nil {
		return nil, fmt.Errorf("voice: list profiles: %w", err)
	}
	defer rows.Close()
	out := make([]VoiceProfile, 0)
	for rows.Next() {
		var p VoiceProfile
		if err := rows.Scan(
			&p.ID, &p.TenantID, &p.OwnerID, &p.AccountID, &p.PersonaID, &p.ProjectID,
			&p.Name, &p.Description, &p.ReferenceAssetID, &p.ReferenceContentType,
			&p.ReferenceSHA256, &p.ReferenceDurationMS, &p.ReferenceSource,
			&p.Authorization.Status,
			&p.Authorization.Source, &p.Authorization.EvidenceAssetID,
			&p.Authorization.ExpiresAt, &p.State, &p.CreatedAt, &p.UpdatedAt,
		); err != nil {
			return nil, fmt.Errorf("voice: scan profile: %w", err)
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

func (s *PostgresVoiceStore) UpdateAuthorization(
	ctx context.Context, tenantID, id string, authorization VoiceAuthorization,
	updatedAt time.Time,
) (VoiceProfile, error) {
	const statement = `UPDATE voice_profiles SET authorization_status=$1,
		authorization_source=$2, authorization_evidence_asset_id=$3,
		authorization_expires_at=$4, updated_at=$5
		WHERE tenant_id=$6 AND id=$7`
	result, err := s.db.ExecContext(ctx, statement,
		authorization.Status, authorization.Source, authorization.EvidenceAssetID,
		authorization.ExpiresAt, updatedAt, tenantID, id,
	)
	if err != nil {
		return VoiceProfile{}, fmt.Errorf("voice: update authorization: %w", err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return VoiceProfile{}, fmt.Errorf("voice: authorization rows: %w", err)
	}
	if affected == 0 {
		return VoiceProfile{}, ErrVoiceNotFound
	}
	return s.GetProfile(ctx, tenantID, id)
}

func (s *PostgresVoiceStore) SetProfileState(
	ctx context.Context, tenantID, id, state string, updatedAt time.Time,
) (VoiceProfile, error) {
	const statement = `UPDATE voice_profiles SET state=$1, updated_at=$2
		WHERE tenant_id=$3 AND id=$4`
	result, err := s.db.ExecContext(ctx, statement, state, updatedAt, tenantID, id)
	if err != nil {
		return VoiceProfile{}, fmt.Errorf("voice: update profile state: %w", err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return VoiceProfile{}, fmt.Errorf("voice: profile state rows: %w", err)
	}
	if affected == 0 {
		return VoiceProfile{}, ErrVoiceNotFound
	}
	return s.GetProfile(ctx, tenantID, id)
}

func (s *PostgresVoiceStore) CreateGrant(ctx context.Context, g ProductGrant) (ProductGrant, error) {
	permissions, _ := json.Marshal(g.Permissions)
	const statement = `INSERT INTO voice_product_grants (
		id, tenant_id, profile_id, product_id, account_id, persona_id, project_id,
		permissions, expires_at, created_by, created_at
	) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)`
	_, err := s.db.ExecContext(ctx, statement,
		g.ID, g.TenantID, g.ProfileID, g.ProductID, g.Scope.AccountID,
		g.Scope.PersonaID, g.Scope.ProjectID, permissions, g.ExpiresAt,
		g.CreatedBy, g.CreatedAt,
	)
	if err != nil {
		return ProductGrant{}, fmt.Errorf("voice: insert grant: %w", err)
	}
	return g, nil
}

func (s *PostgresVoiceStore) ListGrants(
	ctx context.Context, tenantID, profileID string,
) ([]ProductGrant, error) {
	const query = `SELECT id, tenant_id, profile_id, product_id, account_id, persona_id,
		project_id, permissions, expires_at, created_by, created_at
		FROM voice_product_grants WHERE tenant_id=$1 AND profile_id=$2
		ORDER BY created_at`
	rows, err := s.db.QueryContext(ctx, query, tenantID, profileID)
	if err != nil {
		return nil, fmt.Errorf("voice: list grants: %w", err)
	}
	defer rows.Close()
	out := make([]ProductGrant, 0)
	for rows.Next() {
		var g ProductGrant
		var permissions []byte
		if err := rows.Scan(
			&g.ID, &g.TenantID, &g.ProfileID, &g.ProductID, &g.Scope.AccountID,
			&g.Scope.PersonaID, &g.Scope.ProjectID, &permissions, &g.ExpiresAt,
			&g.CreatedBy, &g.CreatedAt,
		); err != nil {
			return nil, fmt.Errorf("voice: scan grant: %w", err)
		}
		_ = json.Unmarshal(permissions, &g.Permissions)
		out = append(out, g)
	}
	return out, rows.Err()
}

func (s *PostgresVoiceStore) DeleteGrant(
	ctx context.Context, tenantID, profileID, grantID string,
) error {
	result, err := s.db.ExecContext(ctx,
		`DELETE FROM voice_product_grants
		 WHERE tenant_id=$1 AND profile_id=$2 AND id=$3`,
		tenantID, profileID, grantID,
	)
	if err != nil {
		return fmt.Errorf("voice: delete grant: %w", err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return fmt.Errorf("voice: delete grant rows: %w", err)
	}
	if affected == 0 {
		return ErrVoiceNotFound
	}
	return nil
}

func (s *PostgresVoiceStore) CreateVersion(
	ctx context.Context, v VoiceModelVersion,
) (VoiceModelVersion, error) {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return VoiceModelVersion{}, fmt.Errorf("voice: begin version insert: %w", err)
	}
	defer tx.Rollback()
	var ignored string
	if err := tx.QueryRowContext(ctx,
		`SELECT id FROM voice_profiles WHERE tenant_id=$1 AND id=$2 FOR UPDATE`,
		v.TenantID, v.ProfileID,
	).Scan(&ignored); errors.Is(err, sql.ErrNoRows) {
		return VoiceModelVersion{}, ErrVoiceNotFound
	} else if err != nil {
		return VoiceModelVersion{}, fmt.Errorf("voice: lock profile: %w", err)
	}
	if v.Version <= 0 {
		if err := tx.QueryRowContext(ctx,
			`SELECT COALESCE(MAX(version),0)+1 FROM voice_model_versions
			 WHERE tenant_id=$1 AND profile_id=$2`,
			v.TenantID, v.ProfileID,
		).Scan(&v.Version); err != nil {
			return VoiceModelVersion{}, fmt.Errorf("voice: next model version: %w", err)
		}
	}
	quality, _ := json.Marshal(v.Quality)
	metadata, _ := json.Marshal(v.Metadata)
	const statement = `INSERT INTO voice_model_versions (
		id, tenant_id, profile_id, version, engine, mode, artifact_asset_id,
		training_job_id, status, quality, metadata, created_by, created_at,
		published_at, published_by
	) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)`
	if _, err := tx.ExecContext(ctx, statement,
		v.ID, v.TenantID, v.ProfileID, v.Version, v.Engine, v.Mode,
		v.ArtifactAssetID, v.TrainingJobID, v.Status, quality, metadata,
		v.CreatedBy, v.CreatedAt, v.PublishedAt, v.PublishedBy,
	); err != nil {
		return VoiceModelVersion{}, fmt.Errorf("voice: insert model version: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return VoiceModelVersion{}, fmt.Errorf("voice: commit model version: %w", err)
	}
	return v, nil
}

func (s *PostgresVoiceStore) GetVersion(
	ctx context.Context, tenantID, profileID, id string,
) (VoiceModelVersion, error) {
	const query = `SELECT id, tenant_id, profile_id, version, engine, mode,
		artifact_asset_id, training_job_id, status, quality, metadata, created_by,
		created_at, published_at, published_by
		FROM voice_model_versions WHERE tenant_id=$1 AND profile_id=$2 AND id=$3`
	var v VoiceModelVersion
	var quality, metadata []byte
	err := s.db.QueryRowContext(ctx, query, tenantID, profileID, id).Scan(
		&v.ID, &v.TenantID, &v.ProfileID, &v.Version, &v.Engine, &v.Mode,
		&v.ArtifactAssetID, &v.TrainingJobID, &v.Status, &quality, &metadata,
		&v.CreatedBy, &v.CreatedAt, &v.PublishedAt, &v.PublishedBy,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return VoiceModelVersion{}, ErrVoiceNotFound
	}
	if err != nil {
		return VoiceModelVersion{}, fmt.Errorf("voice: get model version: %w", err)
	}
	decodeMap(quality, &v.Quality)
	decodeMap(metadata, &v.Metadata)
	return v, nil
}

func (s *PostgresVoiceStore) ListVersions(
	ctx context.Context, tenantID, profileID string,
) ([]VoiceModelVersion, error) {
	const query = `SELECT id, tenant_id, profile_id, version, engine, mode,
		artifact_asset_id, training_job_id, status, quality, metadata, created_by,
		created_at, published_at, published_by
		FROM voice_model_versions WHERE tenant_id=$1 AND profile_id=$2
		ORDER BY version DESC`
	rows, err := s.db.QueryContext(ctx, query, tenantID, profileID)
	if err != nil {
		return nil, fmt.Errorf("voice: list model versions: %w", err)
	}
	defer rows.Close()
	out := make([]VoiceModelVersion, 0)
	for rows.Next() {
		var v VoiceModelVersion
		var quality, metadata []byte
		if err := rows.Scan(
			&v.ID, &v.TenantID, &v.ProfileID, &v.Version, &v.Engine, &v.Mode,
			&v.ArtifactAssetID, &v.TrainingJobID, &v.Status, &quality, &metadata,
			&v.CreatedBy, &v.CreatedAt, &v.PublishedAt, &v.PublishedBy,
		); err != nil {
			return nil, fmt.Errorf("voice: scan model version: %w", err)
		}
		decodeMap(quality, &v.Quality)
		decodeMap(metadata, &v.Metadata)
		out = append(out, v)
	}
	return out, rows.Err()
}

func (s *PostgresVoiceStore) PublishVersion(
	ctx context.Context, tenantID, profileID, id, actor string,
) (VoiceModelVersion, error) {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return VoiceModelVersion{}, fmt.Errorf("voice: begin publish: %w", err)
	}
	defer tx.Rollback()
	var status string
	if err := tx.QueryRowContext(ctx,
		`SELECT status FROM voice_model_versions
		 WHERE tenant_id=$1 AND profile_id=$2 AND id=$3 FOR UPDATE`,
		tenantID, profileID, id,
	).Scan(&status); errors.Is(err, sql.ErrNoRows) {
		return VoiceModelVersion{}, ErrVoiceNotFound
	} else if err != nil {
		return VoiceModelVersion{}, fmt.Errorf("voice: lock model version: %w", err)
	}
	if status != VoiceModelReady {
		return VoiceModelVersion{}, voiceStateError("only ready model versions can be published")
	}
	now := timeNowUTC()
	if _, err := tx.ExecContext(ctx,
		`UPDATE voice_model_versions SET status=$1
		 WHERE tenant_id=$2 AND profile_id=$3 AND status=$4`,
		VoiceModelRetired, tenantID, profileID, VoiceModelPublished,
	); err != nil {
		return VoiceModelVersion{}, fmt.Errorf("voice: retire prior versions: %w", err)
	}
	if _, err := tx.ExecContext(ctx,
		`UPDATE voice_model_versions SET status=$1, published_at=$2, published_by=$3
		 WHERE tenant_id=$4 AND profile_id=$5 AND id=$6`,
		VoiceModelPublished, now, actor, tenantID, profileID, id,
	); err != nil {
		return VoiceModelVersion{}, fmt.Errorf("voice: publish model version: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return VoiceModelVersion{}, fmt.Errorf("voice: commit publish: %w", err)
	}
	return s.GetVersion(ctx, tenantID, profileID, id)
}

func (s *PostgresVoiceStore) CreateTrainingJob(ctx context.Context, j TrainingJob) (TrainingJob, error) {
	config, _ := json.Marshal(j.Config)
	metrics, _ := json.Marshal(j.Metrics)
	const statement = `INSERT INTO voice_training_jobs (
		id, tenant_id, profile_id, engine, executor, idempotency_key, status, progress, error_code,
		error, config, metrics, created_by, created_at, updated_at, started_at, finished_at
	) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17)`
	_, err := s.db.ExecContext(ctx, statement,
		j.ID, j.TenantID, j.ProfileID, j.Engine, j.Executor, j.IdempotencyKey,
		j.Status, j.Progress, j.ErrorCode, j.Error, config, metrics, j.CreatedBy,
		j.CreatedAt, j.UpdatedAt, j.StartedAt, j.FinishedAt,
	)
	if err != nil {
		if strings.Contains(strings.ToLower(err.Error()), "duplicate key") {
			return TrainingJob{}, ErrVoiceDuplicate
		}
		return TrainingJob{}, fmt.Errorf("voice: insert training job: %w", err)
	}
	return j, nil
}

func (s *PostgresVoiceStore) GetTrainingJob(
	ctx context.Context, tenantID, id string,
) (TrainingJob, error) {
	const query = `SELECT id, tenant_id, profile_id, engine, executor, idempotency_key, status,
		progress, error_code, error, config, metrics, created_by, created_at,
		updated_at, started_at, finished_at
		FROM voice_training_jobs WHERE tenant_id=$1 AND id=$2`
	var j TrainingJob
	var config, metrics []byte
	err := s.db.QueryRowContext(ctx, query, tenantID, id).Scan(
		&j.ID, &j.TenantID, &j.ProfileID, &j.Engine, &j.Executor,
		&j.IdempotencyKey, &j.Status, &j.Progress, &j.ErrorCode, &j.Error,
		&config, &metrics, &j.CreatedBy,
		&j.CreatedAt, &j.UpdatedAt, &j.StartedAt, &j.FinishedAt,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return TrainingJob{}, ErrVoiceNotFound
	}
	if err != nil {
		return TrainingJob{}, fmt.Errorf("voice: get training job: %w", err)
	}
	decodeMap(config, &j.Config)
	decodeMap(metrics, &j.Metrics)
	return j, nil
}

func (s *PostgresVoiceStore) ListTrainingJobs(
	ctx context.Context, tenantID, profileID string,
) ([]TrainingJob, error) {
	const query = `SELECT id, tenant_id, profile_id, engine, executor, idempotency_key,
		status, progress, error_code, error, config, metrics, created_by, created_at,
		updated_at, started_at, finished_at
		FROM voice_training_jobs
		WHERE tenant_id=$1 AND ($2='' OR profile_id=$2)
		ORDER BY created_at DESC`
	rows, err := s.db.QueryContext(ctx, query, tenantID, profileID)
	if err != nil {
		return nil, fmt.Errorf("voice: list training jobs: %w", err)
	}
	defer rows.Close()
	out := make([]TrainingJob, 0)
	for rows.Next() {
		var j TrainingJob
		var config, metrics []byte
		if err := rows.Scan(
			&j.ID, &j.TenantID, &j.ProfileID, &j.Engine, &j.Executor,
			&j.IdempotencyKey, &j.Status, &j.Progress, &j.ErrorCode, &j.Error,
			&config, &metrics, &j.CreatedBy, &j.CreatedAt, &j.UpdatedAt,
			&j.StartedAt, &j.FinishedAt,
		); err != nil {
			return nil, fmt.Errorf("voice: scan training job: %w", err)
		}
		decodeMap(config, &j.Config)
		decodeMap(metrics, &j.Metrics)
		out = append(out, j)
	}
	return out, rows.Err()
}

func (s *PostgresVoiceStore) UpdateTrainingJob(ctx context.Context, j TrainingJob) (TrainingJob, error) {
	config, _ := json.Marshal(j.Config)
	metrics, _ := json.Marshal(j.Metrics)
	const statement = `UPDATE voice_training_jobs SET status=$1, progress=$2,
		error_code=$3, error=$4, config=$5, metrics=$6, updated_at=$7,
		started_at=$8, finished_at=$9
		WHERE tenant_id=$10 AND id=$11`
	result, err := s.db.ExecContext(ctx, statement,
		j.Status, j.Progress, j.ErrorCode, j.Error, config, metrics, j.UpdatedAt,
		j.StartedAt, j.FinishedAt, j.TenantID, j.ID,
	)
	if err != nil {
		return TrainingJob{}, fmt.Errorf("voice: update training job: %w", err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return TrainingJob{}, fmt.Errorf("voice: update training job rows: %w", err)
	}
	if affected == 0 {
		return TrainingJob{}, ErrVoiceNotFound
	}
	return j, nil
}

func (s *PostgresVoiceStore) RecordAudit(ctx context.Context, e VoiceAuditEvent) error {
	metadata, _ := json.Marshal(e.Metadata)
	const statement = `INSERT INTO voice_audit_events (
		id, tenant_id, profile_id, model_version_id, product_id, action, actor_id,
		trace_id, decision, error_code, metadata, created_at
	) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)`
	if _, err := s.db.ExecContext(ctx, statement,
		e.ID, e.TenantID, e.ProfileID, e.ModelVersionID, e.ProductID,
		e.Action, e.ActorID, e.TraceID, e.Decision, e.ErrorCode, metadata, e.CreatedAt,
	); err != nil {
		return fmt.Errorf("voice: insert audit: %w", err)
	}
	return nil
}

func (s *PostgresVoiceStore) ListAudit(
	ctx context.Context, tenantID, profileID string, limit int,
) ([]VoiceAuditEvent, error) {
	if limit <= 0 || limit > 500 {
		limit = 100
	}
	const query = `SELECT id, tenant_id, profile_id, model_version_id, product_id,
		action, actor_id, trace_id, decision, error_code, metadata, created_at
		FROM voice_audit_events
		WHERE tenant_id=$1 AND ($2='' OR profile_id=$2)
		ORDER BY created_at DESC LIMIT $3`
	rows, err := s.db.QueryContext(ctx, query, tenantID, profileID, limit)
	if err != nil {
		return nil, fmt.Errorf("voice: list audit: %w", err)
	}
	defer rows.Close()
	out := make([]VoiceAuditEvent, 0)
	for rows.Next() {
		var e VoiceAuditEvent
		var metadata []byte
		if err := rows.Scan(
			&e.ID, &e.TenantID, &e.ProfileID, &e.ModelVersionID, &e.ProductID,
			&e.Action, &e.ActorID, &e.TraceID, &e.Decision, &e.ErrorCode,
			&metadata, &e.CreatedAt,
		); err != nil {
			return nil, fmt.Errorf("voice: scan audit: %w", err)
		}
		decodeMap(metadata, &e.Metadata)
		out = append(out, e)
	}
	return out, rows.Err()
}

func (s *PostgresVoiceStore) Close() error { return s.db.Close() }

func decodeMap(raw []byte, out *map[string]any) {
	if len(raw) == 0 || string(raw) == "null" {
		return
	}
	_ = json.Unmarshal(raw, out)
}
