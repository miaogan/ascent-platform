package capability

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

// PostgresStore persists capability calls in the shared platform database.
type PostgresStore struct {
	db        *sql.DB
	retention time.Duration
}

const callColumns = `id, tenant_id, user_id, capability, model, route, status,
	http_status, error_code, latency_ms, first_token_ms, prompt_tokens,
	completion_tokens, total_tokens, billable_units, billing_unit,
	usage_source, trace_id, created_at`

var schemaStatements = []string{
	// 独立 schema：Grafana 只读账号只拿 observability 的 SELECT，不触碰 public 下
	// 的身份 / 业务表。
	`CREATE SCHEMA IF NOT EXISTS observability`,
	// 兼容旧部署：把 public.capability_calls 原样迁到 observability（保留数据与权限）。
	`DO $$
	BEGIN
		IF to_regclass('public.capability_calls') IS NOT NULL
			AND to_regclass('observability.capability_calls') IS NULL THEN
			ALTER TABLE public.capability_calls SET SCHEMA observability;
		END IF;
	END $$`,
	`CREATE TABLE IF NOT EXISTS observability.capability_calls (
		id                BIGSERIAL PRIMARY KEY,
		tenant_id         VARCHAR(64) NOT NULL,
		user_id           VARCHAR(64) NOT NULL DEFAULT '',
		capability        VARCHAR(32) NOT NULL,
		model             VARCHAR(128) NOT NULL DEFAULT '',
		route             VARCHAR(64) NOT NULL DEFAULT '',
		status            VARCHAR(16) NOT NULL DEFAULT 'success',
		http_status       INT NOT NULL DEFAULT 0,
		error_code        VARCHAR(64) NOT NULL DEFAULT '',
		latency_ms        BIGINT NOT NULL DEFAULT 0,
		first_token_ms    BIGINT NOT NULL DEFAULT 0,
		prompt_tokens     BIGINT NOT NULL DEFAULT 0,
		completion_tokens BIGINT NOT NULL DEFAULT 0,
		total_tokens      BIGINT NOT NULL DEFAULT 0,
		usage_source      VARCHAR(16) NOT NULL DEFAULT 'missing',
		billable_units    BIGINT NOT NULL DEFAULT 0,
		billing_unit      VARCHAR(32) NOT NULL DEFAULT '',
		trace_id          VARCHAR(128) NOT NULL DEFAULT '',
		created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
	)`,
	`CREATE INDEX IF NOT EXISTS idx_capability_calls_tenant_time
		ON observability.capability_calls (tenant_id, created_at DESC)`,
	`CREATE INDEX IF NOT EXISTS idx_capability_calls_user_time
		ON observability.capability_calls (user_id, created_at DESC)`,
	`CREATE INDEX IF NOT EXISTS idx_capability_calls_capability_time
		ON observability.capability_calls (capability, created_at DESC)`,
	`ALTER TABLE observability.capability_calls
		ADD COLUMN IF NOT EXISTS billable_units BIGINT NOT NULL DEFAULT 0`,
	`ALTER TABLE observability.capability_calls
		ADD COLUMN IF NOT EXISTS billing_unit VARCHAR(32) NOT NULL DEFAULT ''`,
}

const schemaLockKey int64 = 0x4e465f43415041 // "NF_CAPA"

// NewPostgresStore opens the database, ensures the schema and drops expired
// rows once at startup.
func NewPostgresStore(dsn string, retentionDays int) (*PostgresStore, error) {
	if strings.TrimSpace(dsn) == "" {
		return nil, errors.New("capability: postgres DSN is empty")
	}
	db, err := sql.Open("pgx", dsn)
	if err != nil {
		return nil, fmt.Errorf("capability: open postgres: %w", err)
	}
	db.SetMaxOpenConns(10)
	db.SetMaxIdleConns(5)
	db.SetConnMaxLifetime(30 * time.Minute)

	if err := db.Ping(); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("capability: ping postgres: %w", err)
	}
	if err := pgmigrate.EnsureSchema(context.Background(), db, schemaLockKey, "capability", schemaStatements); err != nil {
		_ = db.Close()
		return nil, err
	}
	s := &PostgresStore{db: db, retention: retentionWindow(retentionDays)}
	s.prune()
	return s, nil
}

func (s *PostgresStore) Record(ctx context.Context, call Call) error {
	if call.CreatedAt.IsZero() {
		call.CreatedAt = time.Now().UTC()
	}
	call.Status = statusOf(call)
	if call.UsageSource == "" {
		call.UsageSource = UsageSourceMissing
	}
	const insert = `INSERT INTO observability.capability_calls (tenant_id, user_id, capability,
		model, route, status, http_status, error_code, latency_ms, first_token_ms,
		prompt_tokens, completion_tokens, total_tokens, billable_units, billing_unit,
		usage_source, trace_id, created_at)
		VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18)`
	if _, err := s.db.ExecContext(ctx, insert,
		call.TenantID, call.UserID, call.Capability, call.Model, call.Route,
		call.Status, call.HTTPStatus, call.ErrorCode, call.LatencyMS, call.FirstTokenMS,
		call.PromptTokens, call.CompletionTokens, call.TotalTokens, call.BillableUnits,
		call.BillingUnit, call.UsageSource, call.TraceID, call.CreatedAt,
	); err != nil {
		return fmt.Errorf("capability: insert: %w", err)
	}
	return nil
}

func (s *PostgresStore) Calls(ctx context.Context, filter Filter) ([]Call, error) {
	filter = normalizeFilter(filter)
	query := `SELECT ` + callColumns + ` FROM observability.capability_calls WHERE created_at >= $1`
	args := []any{since(filter)}
	if filter.TenantID != "" {
		args = append(args, filter.TenantID)
		query += fmt.Sprintf(" AND tenant_id = $%d", len(args))
	}
	if filter.UserID != "" {
		args = append(args, filter.UserID)
		query += fmt.Sprintf(" AND user_id = $%d", len(args))
	}
	if filter.Capability != "" {
		args = append(args, filter.Capability)
		query += fmt.Sprintf(" AND capability = $%d", len(args))
	}
	args = append(args, filter.Limit)
	query += fmt.Sprintf(" ORDER BY created_at DESC LIMIT $%d", len(args))

	rows, err := s.db.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("capability: list: %w", err)
	}
	defer rows.Close()

	out := make([]Call, 0, filter.Limit)
	for rows.Next() {
		var call Call
		if err := rows.Scan(
			&call.ID, &call.TenantID, &call.UserID, &call.Capability, &call.Model,
			&call.Route, &call.Status, &call.HTTPStatus, &call.ErrorCode,
			&call.LatencyMS, &call.FirstTokenMS, &call.PromptTokens,
			&call.CompletionTokens, &call.TotalTokens, &call.BillableUnits,
			&call.BillingUnit, &call.UsageSource, &call.TraceID, &call.CreatedAt,
		); err != nil {
			return nil, fmt.Errorf("capability: scan: %w", err)
		}
		out = append(out, call)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("capability: rows: %w", err)
	}
	return out, nil
}

func (s *PostgresStore) Usage(ctx context.Context, filter Filter) (UsageSummary, error) {
	filter = normalizeFilter(filter)
	summary := UsageSummary{Days: filter.Days, ByCapability: []CapabilityUsage{}}

	where, args := s.where(filter)
	agg := `SELECT COUNT(*),
		COUNT(*) FILTER (WHERE status = 'error'),
		COALESCE(SUM(prompt_tokens), 0),
		COALESCE(SUM(completion_tokens), 0),
		COALESCE(SUM(total_tokens), 0),
		COALESCE(AVG(latency_ms), 0),
		COALESCE(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms), 0)
		FROM observability.capability_calls ` + where
	row := s.db.QueryRowContext(ctx, agg, args...)
	if err := row.Scan(
		&summary.Calls, &summary.Errors, &summary.PromptTokens,
		&summary.CompletionTokens, &summary.TotalTokens,
		&summary.AvgLatencyMS, &summary.P95LatencyMS,
	); err != nil {
		return summary, fmt.Errorf("capability: usage: %w", err)
	}

	byCap := `SELECT capability, COUNT(*),
		COUNT(*) FILTER (WHERE status = 'error'),
		COALESCE(SUM(prompt_tokens), 0),
		COALESCE(SUM(completion_tokens), 0),
		COALESCE(SUM(total_tokens), 0),
		COALESCE(SUM(billable_units), 0),
		COALESCE(AVG(latency_ms), 0)
		FROM observability.capability_calls ` + where + ` GROUP BY capability ORDER BY capability`
	rows, err := s.db.QueryContext(ctx, byCap, args...)
	if err != nil {
		return summary, fmt.Errorf("capability: usage by capability: %w", err)
	}
	defer rows.Close()
	for rows.Next() {
		var row CapabilityUsage
		if err := rows.Scan(
			&row.Capability, &row.Calls, &row.Errors, &row.PromptTokens,
			&row.CompletionTokens, &row.TotalTokens, &row.BillableUnits, &row.AvgLatencyMS,
		); err != nil {
			return summary, fmt.Errorf("capability: scan capability: %w", err)
		}
		summary.ByCapability = append(summary.ByCapability, row)
	}
	if err := rows.Err(); err != nil {
		return summary, fmt.Errorf("capability: capability rows: %w", err)
	}
	return summary, nil
}

func (s *PostgresStore) Close() error { return s.db.Close() }

func (s *PostgresStore) where(filter Filter) (string, []any) {
	query := `WHERE created_at >= $1`
	args := []any{since(filter)}
	if filter.TenantID != "" {
		args = append(args, filter.TenantID)
		query += fmt.Sprintf(" AND tenant_id = $%d", len(args))
	}
	if filter.UserID != "" {
		args = append(args, filter.UserID)
		query += fmt.Sprintf(" AND user_id = $%d", len(args))
	}
	if filter.Capability != "" {
		args = append(args, filter.Capability)
		query += fmt.Sprintf(" AND capability = $%d", len(args))
	}
	return query, args
}

func (s *PostgresStore) prune() {
	if s.retention <= 0 {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if _, err := s.db.ExecContext(ctx,
		`DELETE FROM observability.capability_calls WHERE created_at < $1`,
		time.Now().UTC().Add(-s.retention),
	); err != nil {
		_ = err
	}
}
