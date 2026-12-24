package account

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/testpg"
)

func seedSyncAccount(t *testing.T, pool *pgxpool.Pool) {
	t.Helper()
	now := time.Now().UTC()
	if _, err := pool.Exec(context.Background(), `
		INSERT INTO accounts (id, broker, mode, currency, equity, balance, initial_equity,
			day_start_equity, day_start_at, week_start_equity, week_start_at, peak_equity,
			day_pnl, halted, broker_login, broker_server)
		VALUES (1, 'exness', 'hedging', 'USD', 10000, 10000, 10000, 10000, $1, 10000, $1, 10000, 0, false, 123, 'srv')`,
		now); err != nil {
		t.Fatalf("seed accounts: %v", err)
	}
	if _, err := pool.Exec(context.Background(), `
		INSERT INTO account_guardrails (account_id, daily_dd_pct, weekly_dd_pct, kill_dd_pct, max_risk_pct, max_positions)
		VALUES (1, 3, 8, 20, 1, 1)`); err != nil {
		t.Fatalf("seed guardrails: %v", err)
	}
}

func formatFloat(v float64) string {
	return strconv.FormatFloat(v, 'f', -1, 64)
}

func newMockAccountServer(t *testing.T, equity float64, positionsBody string, dealsStatus int) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/account":
			_, _ = w.Write([]byte(`{"login":123,"server":"srv","currency":"USD","balance":` + formatFloat(equity) +
				`,"equity":` + formatFloat(equity) + `,"margin":0,"margin_free":` + formatFloat(equity) + `,"leverage":100}`))
		case "/positions":
			_, _ = w.Write([]byte(positionsBody))
		case "/deals":
			w.WriteHeader(dealsStatus)
			_, _ = w.Write([]byte(`{"error":"deals unavailable"}`))
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(srv.Close)
	return srv
}

func TestSyncOnceIntegration(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()
	t.Run("deals failure does not skip mandatory breaker halt", func(t *testing.T) {
		testpg.Reset(t, st)
		seedSyncAccount(t, st.Pool)
		if _, err := st.Pool.Exec(ctx, `UPDATE accounts SET flow_cursor_ticket = NULL WHERE id = 1`); err != nil {
			t.Fatal(err)
		}
		srv := newMockAccountServer(t, 9500, `{"positions":[]}`, http.StatusServiceUnavailable)
		s := New(st.Pool, market.New(srv.URL), 20)
		err := s.SyncOnce(ctx)
		if err == nil {
			t.Fatal("expected deals fetch error to be surfaced")
		}
		var halted bool
		if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil {
			t.Fatal(err)
		}
		if !halted {
			t.Fatal("daily drawdown halt was skipped because /deals failed")
		}
		var source string
		if err := st.Pool.QueryRow(ctx, `SELECT source FROM halts WHERE cleared_at IS NULL ORDER BY id DESC LIMIT 1`).Scan(&source); err != nil {
			t.Fatalf("halt row missing: %v", err)
		}
		if source != "account-daily" {
			t.Fatalf("halt source = %q, want account-daily", source)
		}
	})
	t.Run("deals failure without breaker still halts fail-closed", func(t *testing.T) {
		testpg.Reset(t, st)
		seedSyncAccount(t, st.Pool)
		if _, err := st.Pool.Exec(ctx, `UPDATE accounts SET flow_cursor_ticket = NULL WHERE id = 1`); err != nil {
			t.Fatal(err)
		}
		srv := newMockAccountServer(t, 10000, `{"positions":[]}`, http.StatusServiceUnavailable)
		s := New(st.Pool, market.New(srv.URL), 20)
		if err := s.SyncOnce(ctx); err == nil {
			t.Fatal("expected capital-flow error to be surfaced")
		}
		var halted bool
		if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil {
			t.Fatal(err)
		}
		if !halted {
			t.Fatal("deals fetch failure did not halt fail-closed")
		}
		var source, reason string
		if err := st.Pool.QueryRow(ctx, `SELECT source, reason FROM halts WHERE cleared_at IS NULL ORDER BY id DESC LIMIT 1`).Scan(&source, &reason); err != nil {
			t.Fatal(err)
		}
		if source != "account-sync" || !strings.Contains(reason, "capital flow sync unavailable") {
			t.Fatalf("halt source=%q reason=%q", source, reason)
		}
	})
	t.Run("untracked broker position halts account", func(t *testing.T) {
		testpg.Reset(t, st)
		seedSyncAccount(t, st.Pool)
		if _, err := st.Pool.Exec(ctx, `UPDATE accounts SET flow_cursor_ticket = 7 WHERE id = 1`); err != nil {
			t.Fatal(err)
		}
		srv := newMockAccountServer(t, 10000, `{"positions":[{"ticket":999,"symbol":"XAUUSDm","type":0,"volume":0.01,"price_open":100,"sl":90,"tp":110,"profit":0}]}`, http.StatusOK)
		s := New(st.Pool, market.New(srv.URL), 20)
		if err := s.SyncOnce(ctx); err == nil || !strings.Contains(err.Error(), "999") {
			t.Fatalf("expected untracked broker position error, got %v", err)
		}
		var halted bool
		if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil {
			t.Fatal(err)
		}
		if !halted {
			t.Fatal("untracked broker position did not halt account")
		}
		var source, reason string
		if err := st.Pool.QueryRow(ctx, `SELECT source, reason FROM halts WHERE cleared_at IS NULL ORDER BY id DESC LIMIT 1`).Scan(&source, &reason); err != nil {
			t.Fatal(err)
		}
		if source != "account-reconcile" || !strings.Contains(reason, "999") {
			t.Fatalf("halt source=%q reason=%q", source, reason)
		}
	})
	t.Run("HaltNow and ResumeNow serialize ownership", func(t *testing.T) {
		testpg.Reset(t, st)
		seedSyncAccount(t, st.Pool)
		if err := HaltNow(ctx, st.Pool, "manual test", "source-a"); err != nil {
			t.Fatalf("HaltNow: %v", err)
		}
		var halted bool
		if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil || !halted {
			t.Fatalf("halted=%v err=%v", halted, err)
		}
		if err := ResumeNow(ctx, st.Pool, "source-b"); !errors.Is(err, ErrNotOwner) {
			t.Fatalf("ResumeNow wrong owner: expected ErrNotOwner, got %v", err)
		}
		if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil || !halted {
			t.Fatalf("wrong owner cleared halt: halted=%v err=%v", halted, err)
		}
		if err := ResumeNow(ctx, st.Pool, "source-a"); err != nil {
			t.Fatalf("ResumeNow owner: %v", err)
		}
		if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil || halted {
			t.Fatalf("owner resume did not clear halt: halted=%v err=%v", halted, err)
		}
	})
	t.Run("HaltNow enqueues single idempotent halt notification in full mode", func(t *testing.T) {
		testpg.Reset(t, st)
		seedSyncAccount(t, st.Pool)
		if _, err := st.Pool.Exec(ctx, `UPDATE account_guardrails SET execution_mode = 'full' WHERE account_id = 1`); err != nil {
			t.Fatal(err)
		}
		if err := HaltNow(ctx, st.Pool, "broker position absent: 123", "monitor-reconcile"); err != nil {
			t.Fatalf("first HaltNow: %v", err)
		}
		if err := HaltNow(ctx, st.Pool, "broker position absent: 123", "monitor-reconcile"); err != nil {
			t.Fatalf("second HaltNow: %v", err)
		}
		var count int
		if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM notifications WHERE kind = 'halt'`).Scan(&count); err != nil {
			t.Fatal(err)
		}
		if count != 1 {
			t.Fatalf("halt notifications = %d, want 1 (idempotent)", count)
		}
	})
	t.Run("SyncOnce records halt-close reason and updates broker name from server", func(t *testing.T) {
		testpg.Reset(t, st)
		seedSyncAccount(t, st.Pool)
		if _, err := st.Pool.Exec(ctx, `UPDATE accounts SET broker_server = 'FundedNext-Server', flow_cursor_ticket = 7, halted = true WHERE id = 1`); err != nil {
			t.Fatal(err)
		}
		if _, err := st.Pool.Exec(ctx, `INSERT INTO halts (reason, source) VALUES ('untracked', 'monitor-reconcile')`); err != nil {
			t.Fatal(err)
		}
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Content-Type", "application/json")
			switch r.URL.Path {
			case "/account":
				_, _ = w.Write([]byte(`{"login":123,"server":"FundedNext-Server","currency":"USD","balance":10000,"equity":10000,"margin":0,"margin_free":10000,"leverage":100}`))
			case "/positions":
				_, _ = w.Write([]byte(`{"positions":[{"ticket":777,"symbol":"NDX100","type":1,"volume":0.05,"price_open":27972.17,"sl":28054.17,"tp":27811.38,"profit":2.82}]}`))
			case "/close":
				_, _ = w.Write([]byte(`{"price":27966.53,"retcode":10009}`))
			case "/deals":
				_, _ = w.Write([]byte(`{"deals":[{"ticket":1,"order":1,"position":777,"symbol":"NDX100","type":0,"entry":1,"volume":0.05,"price":27966.53,"profit":2.82,"commission":0,"swap":0,"time":` + strconv.FormatInt(time.Now().UTC().Unix(), 10) + `}]}`))
			default:
				http.NotFound(w, r)
			}
		}))
		defer srv.Close()
		var gotTicket, gotReason string
		s := New(st.Pool, market.New(srv.URL), 20)
		s.SetCloseRecorder(func(_ context.Context, ticket string, _ float64, reason string, _ market.PositionCosts) error {
			gotTicket = ticket
			gotReason = reason
			return nil
		})
		_ = s.SyncOnce(ctx)
		if gotTicket != "777" || gotReason != "halt:monitor-reconcile" {
			t.Fatalf("close recorder got ticket=%q reason=%q, want 777 / halt:monitor-reconcile", gotTicket, gotReason)
		}
		var brokerName string
		if err := st.Pool.QueryRow(ctx, `SELECT broker FROM accounts WHERE id = 1`).Scan(&brokerName); err != nil {
			t.Fatal(err)
		}
		if brokerName != "fundednext" {
			t.Fatalf("accounts.broker = %q, want fundednext", brokerName)
		}
	})
	t.Run("SyncOnce adopts late-filled unknown intent via reconciler without halting", func(t *testing.T) {
		testpg.Reset(t, st)
		seedSyncAccount(t, st.Pool)
		if _, err := st.Pool.Exec(ctx, `UPDATE accounts SET flow_cursor_ticket = 7 WHERE id = 1`); err != nil {
			t.Fatal(err)
		}
		srv := newMockAccountServer(t, 10000, `{"positions":[{"ticket":888,"symbol":"USTEC.c","type":1,"volume":0.10,"price_open":27914.72,"sl":28037.5,"tp":27664.71,"profit":0}]}`, http.StatusOK)
		s := New(st.Pool, market.New(srv.URL), 20)
		var reconciledTicket int64
		s.SetLateFillReconciler(func(_ context.Context, pos market.Position) (bool, error) {
			reconciledTicket = pos.Ticket
			return true, nil
		})
		if err := s.SyncOnce(ctx); err != nil {
			t.Fatalf("SyncOnce unexpected error after late-fill adoption: %v", err)
		}
		if reconciledTicket != 888 {
			t.Fatalf("reconciledTicket = %d, want 888", reconciledTicket)
		}
		var halted bool
		if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil || halted {
			t.Fatalf("account should not halt when late fill adopted: halted=%v err=%v", halted, err)
		}
	})
}
