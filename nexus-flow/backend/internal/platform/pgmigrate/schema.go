// Package pgmigrate serializes idempotent PostgreSQL schema bootstrap across
// service replicas.
package pgmigrate

import (
	"context"
	"database/sql"
	"fmt"
)

// EnsureSchema runs every statement while holding one transaction-scoped
// advisory lock. The same advisory key must be reused by every process that
// creates the same table set.
func EnsureSchema(
	ctx context.Context, db *sql.DB, key int64, component string, statements []string,
) error {
	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("%s: begin migration: %w", component, err)
	}
	defer func() { _ = tx.Rollback() }()
	if _, err := tx.ExecContext(ctx, `SELECT pg_advisory_xact_lock($1)`, key); err != nil {
		return fmt.Errorf("%s: migration lock: %w", component, err)
	}
	for _, statement := range statements {
		if _, err := tx.ExecContext(ctx, statement); err != nil {
			return fmt.Errorf("%s: migrate: %w", component, err)
		}
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("%s: commit migration: %w", component, err)
	}
	return nil
}
