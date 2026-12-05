package store

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// Store owns the single Postgres pool. Migrations are idempotent and run on
// every start so a fresh volume and an existing one take the same path.
type Store struct {
	Pool *pgxpool.Pool
}

// Open connects and applies every .sql file in migrationsDir in name order.
func Open(ctx context.Context, dsn, migrationsDir string) (*Store, error) {
	cfg, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		return nil, fmt.Errorf("store: parse dsn: %w", err)
	}
	pool, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		return nil, fmt.Errorf("store: connect: %w", err)
	}
	s := &Store{Pool: pool}

	entries, err := os.ReadDir(migrationsDir)
	if err != nil {
		pool.Close()
		return nil, fmt.Errorf("store: read migrations: %w", err)
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].Name() < entries[j].Name() })

	migCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	if _, err := pool.Exec(migCtx, `
		CREATE TABLE IF NOT EXISTS schema_migrations (
			name TEXT PRIMARY KEY,
			applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
		)`); err != nil {
		pool.Close()
		return nil, fmt.Errorf("store: create schema_migrations: %w", err)
	}
	for _, entry := range entries {
		if entry.IsDir() || filepath.Ext(entry.Name()) != ".sql" {
			continue
		}
		var applied bool
		if err := pool.QueryRow(migCtx, "SELECT EXISTS (SELECT 1 FROM schema_migrations WHERE name = $1)", entry.Name()).Scan(&applied); err != nil {
			pool.Close()
			return nil, fmt.Errorf("store: check %s: %w", entry.Name(), err)
		}
		if applied {
			continue
		}
		body, err := os.ReadFile(filepath.Join(migrationsDir, entry.Name()))
		if err != nil {
			pool.Close()
			return nil, fmt.Errorf("store: read %s: %w", entry.Name(), err)
		}
		tx, err := pool.Begin(migCtx)
		if err != nil {
			pool.Close()
			return nil, fmt.Errorf("store: begin %s: %w", entry.Name(), err)
		}
		if _, err := tx.Exec(migCtx, string(body)); err != nil {
			_ = tx.Rollback(migCtx)
			pool.Close()
			return nil, fmt.Errorf("store: migrate %s: %w", entry.Name(), err)
		}
		if _, err := tx.Exec(migCtx, "INSERT INTO schema_migrations (name) VALUES ($1)", entry.Name()); err != nil {
			_ = tx.Rollback(migCtx)
			pool.Close()
			return nil, fmt.Errorf("store: record %s: %w", entry.Name(), err)
		}
		if err := tx.Commit(migCtx); err != nil {
			pool.Close()
			return nil, fmt.Errorf("store: commit %s: %w", entry.Name(), err)
		}
	}
	return s, nil
}

func (s *Store) Close() { s.Pool.Close() }

func (s *Store) Ping(ctx context.Context) error { return s.Pool.Ping(ctx) }
