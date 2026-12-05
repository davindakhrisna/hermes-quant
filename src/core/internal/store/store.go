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
	for _, entry := range entries {
		if entry.IsDir() || filepath.Ext(entry.Name()) != ".sql" {
			continue
		}
		body, err := os.ReadFile(filepath.Join(migrationsDir, entry.Name()))
		if err != nil {
			pool.Close()
			return nil, fmt.Errorf("store: read %s: %w", entry.Name(), err)
		}
		if _, err := pool.Exec(migCtx, string(body)); err != nil {
			pool.Close()
			return nil, fmt.Errorf("store: migrate %s: %w", entry.Name(), err)
		}
	}
	return s, nil
}

func (s *Store) Close() { s.Pool.Close() }

func (s *Store) Ping(ctx context.Context) error { return s.Pool.Ping(ctx) }
