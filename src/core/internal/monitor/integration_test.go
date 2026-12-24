package monitor

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/testpg"
)

func TestCheckOnceHaltsOnBrokerPositionAbsentFromLedger(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity)
		VALUES (1, 'exness', 'hedging', 'USD', 10000)`); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO account_guardrails (account_id, no_weekend_holding, no_overnight_holding, execution_mode)
		VALUES (1, false, false, 'auto')`); err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.URL.Path == "/positions" {
			_, _ = w.Write([]byte(`{"positions":[{"ticket":555,"symbol":"XAUUSDm","type":0,"volume":0.01,"price_open":100,"sl":90,"tp":110,"profit":0}]}`))
			return
		}
		http.NotFound(w, r)
	}))
	defer srv.Close()
	gw := gateway.New(st.Pool, broker.NewFake(100))
	m := New(st.Pool, gw, market.New(srv.URL))
	err := m.CheckOnce(ctx)
	if err == nil || !strings.Contains(err.Error(), "555") {
		t.Fatalf("CheckOnce error = %v, want untracked position mismatch", err)
	}
	var halted bool
	if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil {
		t.Fatal(err)
	}
	if !halted {
		t.Fatal("monitor did not halt account on broker position absent from ledger")
	}
	var source string
	if err := st.Pool.QueryRow(ctx, `SELECT source FROM halts WHERE cleared_at IS NULL ORDER BY id DESC LIMIT 1`).Scan(&source); err != nil {
		t.Fatal(err)
	}
	if source != "monitor-reconcile" {
		t.Fatalf("halt source = %q, want monitor-reconcile", source)
	}
}

func TestCheckOnceAutoReconcilesLateFillMatchingUnknownIntent(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity)
		VALUES (1, 'fundednext', 'hedging', 'USD', 4731.81)`); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO account_guardrails (account_id, no_weekend_holding, no_overnight_holding, execution_mode, allow_live)
		VALUES (1, false, false, 'full', true)`); err != nil {
		t.Fatal(err)
	}
	var wsID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('live-ustec', 'live', 'hash-late-1', 'admin', 'USTEC') RETURNING id`).Scan(&wsID); err != nil {
		t.Fatal(err)
	}
	var intentID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO intents (workspace_id, idem_key, state, payload, reject_reason)
		VALUES ($1, 'runner-late-1', 'unknown',
			jsonb_build_object('workspace_id', $1::bigint, 'symbol', 'NDX100', 'side', 'sell', 'risk_pct', 1, 'sl', 28037.5, 'tp', 27664.71),
			'market: /order: status 503: gui order not confirmed within 6.0s')
		RETURNING id`, wsID).Scan(&intentID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO copilot_signals (workspace_id, bar_ts, symbol, timeframe, side, entry_price, sl, tp, volume, risk_pct)
		VALUES ($1, 1798069500, 'NDX100', 'M15', 'sell', 27913.24, 28037.5, 27664.71, 0.03, 1.0)`, wsID); err != nil {
		t.Fatal(err)
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/positions":
			_, _ = w.Write([]byte(`{"positions":[{"ticket":218302946,"symbol":"NDX100","type":1,"volume":0.03,"price_open":27914.72,"sl":28037.5,"tp":27664.71,"profit":0}]}`))
		case "/symbol":
			_, _ = w.Write([]byte(`{"name":"NDX100","contract_size":10,"tick_size":0.01,"tick_value":0.1,"volume_min":0.01,"volume_max":40,"volume_step":0.01,"digits":2}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	gw := gateway.New(st.Pool, broker.NewFake(27914.72))
	m := New(st.Pool, gw, market.New(srv.URL))
	if err := m.CheckOnce(ctx); err != nil {
		t.Fatalf("CheckOnce unexpected error: %v", err)
	}

	var halted bool
	if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil {
		t.Fatal(err)
	}
	if halted {
		t.Fatal("account was halted despite unique matching unknown intent")
	}
	var intentState string
	if err := st.Pool.QueryRow(ctx, `SELECT state FROM intents WHERE id = $1`, intentID).Scan(&intentState); err != nil {
		t.Fatal(err)
	}
	if intentState != "filled" {
		t.Fatalf("intent state = %q, want filled", intentState)
	}
	var posCount, fillCount, notifCount int
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM positions WHERE ticket = '218302946'`).Scan(&posCount); err != nil || posCount != 1 {
		t.Fatalf("positions count = %d (err=%v), want 1", posCount, err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM fills WHERE intent_id = $1 AND ticket = '218302946'`, intentID).Scan(&fillCount); err != nil || fillCount != 1 {
		t.Fatalf("fills count = %d (err=%v), want 1", fillCount, err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM notifications WHERE kind = 'trade_executed'`).Scan(&notifCount); err != nil || notifCount != 1 {
		t.Fatalf("trade_executed notifications = %d (err=%v), want 1", notifCount, err)
	}
	var sigStatus string
	if err := st.Pool.QueryRow(ctx, `SELECT status FROM copilot_signals WHERE workspace_id = $1`, wsID).Scan(&sigStatus); err != nil || sigStatus != "acknowledged" {
		t.Fatalf("copilot signal status = %q (err=%v), want acknowledged", sigStatus, err)
	}

	// Idempotency: a second CheckOnce must not halt or duplicate fills/notifications.
	if err := m.CheckOnce(ctx); err != nil {
		t.Fatalf("second CheckOnce error: %v", err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM fills WHERE intent_id = $1`, intentID).Scan(&fillCount); err != nil || fillCount != 1 {
		t.Fatalf("fills count after replay = %d, want 1", fillCount)
	}
}

func TestCheckOnceFailsClosedOnAmbiguousUnknownIntents(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity)
		VALUES (1, 'fundednext', 'hedging', 'USD', 4731.81)`); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO account_guardrails (account_id, no_weekend_holding, no_overnight_holding, execution_mode)
		VALUES (1, false, false, 'full')`); err != nil {
		t.Fatal(err)
	}
	var wsID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('live-ustec', 'live', 'hash-ambig-1', 'admin', 'USTEC') RETURNING id`).Scan(&wsID); err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{"ambig-1", "ambig-2"} {
		if _, err := st.Pool.Exec(ctx, `
			INSERT INTO intents (workspace_id, idem_key, state, payload)
			VALUES ($1, $2, 'unknown',
				jsonb_build_object('workspace_id', $1::bigint, 'symbol', 'NDX100', 'side', 'sell', 'risk_pct', 1, 'sl', 28037.5, 'tp', 27664.71))`,
			wsID, key); err != nil {
			t.Fatal(err)
		}
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.URL.Path == "/positions" {
			_, _ = w.Write([]byte(`{"positions":[{"ticket":218302946,"symbol":"NDX100","type":1,"volume":0.03,"price_open":27914.72,"sl":28037.5,"tp":27664.71,"profit":0}]}`))
			return
		}
		http.NotFound(w, r)
	}))
	defer srv.Close()

	gw := gateway.New(st.Pool, broker.NewFake(27914.72))
	m := New(st.Pool, gw, market.New(srv.URL))
	if err := m.CheckOnce(ctx); err == nil {
		t.Fatal("expected fail-closed error on ambiguous unknown intents")
	}
	var halted bool
	if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil || !halted {
		t.Fatalf("expected account halted on ambiguous match, halted=%v err=%v", halted, err)
	}
}
