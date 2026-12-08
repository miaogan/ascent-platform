package asset

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	_ "github.com/jackc/pgx/v5/stdlib"
	"github.com/nexusflow/nexusflow/backend/internal/platform/pgmigrate"
)

type PostgresStore struct {
	db *sql.DB
}

const assetColumns = `id, tenant_id, owner_id, kind, file_name, content_type,
	size_bytes, sha256, object_key, created_at`

var schemaStatements = []string{
	`CREATE TABLE IF NOT EXISTS speech_assets (
		id TEXT PRIMARY KEY,
		tenant_id TEXT NOT NULL,
		owner_id TEXT NOT NULL DEFAULT '',
		kind VARCHAR(32) NOT NULL,
		file_name TEXT NOT NULL,
		content_type VARCHAR(128) NOT NULL,
		size_bytes BIGINT NOT NULL,
		sha256 CHAR(64) NOT NULL,
		object_key TEXT NOT NULL,
		created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
		UNIQUE (tenant_id, object_key)
	)`,
	`CREATE INDEX IF NOT EXISTS speech_assets_tenant_created_idx
		ON speech_assets (tenant_id, created_at DESC)`,
}

const schemaLockKey int64 = 0x4e465f4153534554 // "NF_ASSET"

func NewPostgresStore(ctx context.Context, dsn string) (*PostgresStore, error) {
	if strings.TrimSpace(dsn) == "" {
		return nil, errors.New("asset: postgres DSN is empty")
	}
	db, err := sql.Open("pgx", dsn)
	if err != nil {
		return nil, fmt.Errorf("asset: open postgres: %w", err)
	}
	db.SetMaxOpenConns(10)
	db.SetMaxIdleConns(5)
	db.SetConnMaxLifetime(30 * time.Minute)
	if err := db.PingContext(ctx); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("asset: ping postgres: %w", err)
	}
	if err := pgmigrate.EnsureSchema(ctx, db, schemaLockKey, "asset", schemaStatements); err != nil {
		_ = db.Close()
		return nil, err
	}
	return &PostgresStore{db: db}, nil
}

func (s *PostgresStore) Create(ctx context.Context, a Asset) (Asset, error) {
	const insert = `INSERT INTO speech_assets (` + assetColumns + `)
		VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)`
	_, err := s.db.ExecContext(ctx, insert,
		a.ID, a.TenantID, a.OwnerID, a.Kind, a.FileName, a.ContentType,
		a.SizeBytes, a.SHA256, a.ObjectKey, a.CreatedAt,
	)
	if err != nil {
		return Asset{}, fmt.Errorf("asset: insert: %w", err)
	}
	return a, nil
}

func (s *PostgresStore) Get(ctx context.Context, tenantID, id string) (Asset, error) {
	const query = `SELECT ` + assetColumns + ` FROM speech_assets
		WHERE tenant_id = $1 AND id = $2`
	var a Asset
	err := s.db.QueryRowContext(ctx, query, tenantID, id).Scan(
		&a.ID, &a.TenantID, &a.OwnerID, &a.Kind, &a.FileName, &a.ContentType,
		&a.SizeBytes, &a.SHA256, &a.ObjectKey, &a.CreatedAt,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return Asset{}, ErrNotFound
	}
	if err != nil {
		return Asset{}, fmt.Errorf("asset: get: %w", err)
	}
	return a, nil
}

func (s *PostgresStore) Delete(ctx context.Context, tenantID, id string) error {
	result, err := s.db.ExecContext(ctx,
		`DELETE FROM speech_assets WHERE tenant_id = $1 AND id = $2`, tenantID, id)
	if err != nil {
		return fmt.Errorf("asset: delete: %w", err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return fmt.Errorf("asset: delete rows: %w", err)
	}
	if affected == 0 {
		return ErrNotFound
	}
	return nil
}

func (s *PostgresStore) Close() error { return s.db.Close() }
