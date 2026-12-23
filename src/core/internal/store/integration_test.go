package store_test

import (
	"context"
	"testing"

	"hermes-quant/core/internal/testpg"
)

func TestFreshDatabaseDefaultsAllowLiveFalseAndHasRejectReason(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity)
		VALUES (1, 'exness', 'hedging', 'USD', 10000)`); err != nil {
		t.Fatalf("insert account: %v", err)
	}
	if _, err := st.Pool.Exec(ctx, `INSERT INTO account_guardrails (account_id) VALUES (1)`); err != nil {
		t.Fatalf("insert guardrails: %v", err)
	}
	var allowLive bool
	if err := st.Pool.QueryRow(ctx, `SELECT allow_live FROM account_guardrails WHERE account_id = 1`).Scan(&allowLive); err != nil {
		t.Fatalf("read allow_live: %v", err)
	}
	if allowLive {
		t.Fatal("fresh account_guardrails row must default allow_live=false")
	}
	var id int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('w', 'draft', 'hash-reject', 'test', 'XAUUSD') RETURNING id`).Scan(&id); err != nil {
		t.Fatalf("insert workspace: %v", err)
	}
	var intentID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO intents (workspace_id, idem_key, state, payload, reject_reason)
		VALUES ($1, 'k', 'rejected', '{}'::jsonb, 'risk:test') RETURNING id`, id).Scan(&intentID); err != nil {
		t.Fatalf("insert rejected intent with reject_reason: %v", err)
	}
	var reason string
	if err := st.Pool.QueryRow(ctx, `SELECT reject_reason FROM intents WHERE id = $1`, intentID).Scan(&reason); err != nil || reason != "risk:test" {
		t.Fatalf("reject_reason = %q err=%v", reason, err)
	}
}
