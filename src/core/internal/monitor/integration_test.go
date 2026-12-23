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
