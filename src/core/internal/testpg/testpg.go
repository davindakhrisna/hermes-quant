package testpg

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"hermes-quant/core/internal/store"
)

// Open starts an isolated ephemeral PostgreSQL cluster in a temp directory,
// applies every SQL migration, and returns the migrated store. Tests skip when
// the postgres binaries are not available in PATH or when running as root
// (initdb refuses to run as root).
func Open(t *testing.T) *store.Store {
	t.Helper()
	if os.Geteuid() == 0 {
		t.Skip("testpg: initdb refuses to run as root")
	}
	if _, err := exec.LookPath("initdb"); err != nil {
		t.Skip("testpg: initdb not available")
	}
	if _, err := exec.LookPath("pg_ctl"); err != nil {
		t.Skip("testpg: pg_ctl not available")
	}
	dir := t.TempDir()
	data := filepath.Join(dir, "data")
	logPath := filepath.Join(dir, "postgres.log")
	// Unix-domain socket paths are limited to ~104 bytes; CI temp roots plus
	// long test names exceed that, so keep the socket directory short.
	socketDir, err := os.MkdirTemp("/tmp", "hqpg-")
	if err != nil {
		socketDir = t.TempDir()
	}
	t.Cleanup(func() { _ = os.RemoveAll(socketDir) })
	run := func(name string, args ...string) error {
		cmd := exec.Command(name, args...)
		out, err := cmd.CombinedOutput()
		if err != nil {
			return fmt.Errorf("%s %s: %w: %s", name, strings.Join(args, " "), err, string(out))
		}
		return nil
	}
	if err := run("initdb", "-D", data, "-A", "trust", "-U", "postgres", "--no-locale", "--encoding=UTF8", "--no-sync"); err != nil {
		t.Skipf("testpg: initdb failed: %v", err)
	}
	if err := run("pg_ctl", "-D", data, "-l", logPath, "-o", fmt.Sprintf("-k %s -h '' -c fsync=off -c synchronous_commit=off -c full_page_writes=off", socketDir), "-w", "start"); err != nil {
		logContent, _ := os.ReadFile(logPath)
		t.Fatalf("testpg: start postgres: %v (postgres.log: %s)", err, strings.TrimSpace(string(logContent)))
	}
	t.Cleanup(func() {
		_ = exec.Command("pg_ctl", "-D", data, "-m", "fast", "-w", "stop").Run()
	})
	dsn := fmt.Sprintf("postgres://postgres@/postgres?host=%s&sslmode=disable", socketDir)
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	st, err := store.Open(ctx, dsn, migrationsDir(t))
	if err != nil {
		t.Fatalf("testpg: open store: %v", err)
	}
	t.Cleanup(st.Close)
	return st
}

func migrationsDir(t *testing.T) string {
	t.Helper()
	_, file, _, ok := runtime.Caller(0)
	if !ok {
		t.Fatal("testpg: runtime.Caller failed")
	}
	return filepath.Join(filepath.Dir(file), "..", "store", "migrations")
}

// Reset clears mutable control-plane tables while preserving large seed tables
// such as the news calendar, so subtests can share one migrated database.
func Reset(t *testing.T, st *store.Store) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if _, err := st.Pool.Exec(ctx, `
		TRUNCATE TABLE workspaces, accounts, account_guardrails, intents, fills, positions,
			trades, halts, replay_tests, replay_trades, replay_cursors, paper_tracks,
			paper_trades, canonical_symbols, bootstrap_markers, knowledge_cards,
			broker_settings, whatsapp_config RESTART IDENTITY CASCADE`); err != nil {
		t.Fatalf("testpg: reset: %v", err)
	}
}
