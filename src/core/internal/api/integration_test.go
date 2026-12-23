package api

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/testpg"
)

func TestResetInitialEquityClearsDrawdownAndFlowState(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	ctx := context.Background()
	p, err := resolveGuardrailsUpdate(guardrailsUpdate{Profile: "standard"})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity, balance, initial_equity,
			day_start_equity, day_start_at, week_start_equity, week_start_at, peak_equity,
			day_pnl, halted, flow_cursor_ticket, broker_login, broker_server)
		VALUES (1, 'exness', 'hedging', 'USD', 12345, 12000, 10000, 10000, now() - interval '2 days',
			10000, now() - interval '8 days', 15000, -500, false, 99, 123, 'srv')`); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO account_guardrails (account_id, profile, max_risk_pct, daily_dd_pct, weekly_dd_pct,
			kill_dd_pct, max_positions, max_consec_losses, dd_mode, profit_target_pct,
			gate_target_trades, gate_min_expectancy_r, gate_min_profit_factor,
			gate_max_drawdown_r, gate_min_last50_r, no_weekend_holding, no_overnight_holding)
		VALUES (1, $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)`,
		p.Name, p.MaxRiskPct, p.DailyDDPct, p.WeeklyDDPct, p.KillDDPct, p.MaxPositions,
		p.MaxConsecLosses, p.DDMode, p.ProfitTargetPct, p.GateTargetTrades,
		p.GateMinExpectancyR, p.GateMinPF, p.GateMaxDDR, p.GateMinLast50R,
		p.NoWeekendHolding, p.NoOvernightHolding); err != nil {
		t.Fatal(err)
	}
	gw := gateway.New(st.Pool, broker.NewFake(100))
	h := New(gw, st.Pool, nil, nil)
	req := httptest.NewRequest(http.MethodPost, "/api/settings/guardrails",
		bytes.NewBufferString(`{"profile":"standard","reset_initial_equity":true}`))
	req.Header.Set("X-Admin-Token", "secret-human-token")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("guardrails reset status=%d body=%s", rec.Code, rec.Body.String())
	}
	var initialEquity, peak, dayStart, weekStart, dayPnL float64
	var flowCursor *int64
	var dayStartAt, weekStartAt *time.Time
	if err := st.Pool.QueryRow(ctx, `
		SELECT initial_equity, peak_equity, day_start_equity, week_start_equity,
		       day_pnl, flow_cursor_ticket, day_start_at, week_start_at
		FROM accounts WHERE id = 1`).Scan(
		&initialEquity, &peak, &dayStart, &weekStart, &dayPnL, &flowCursor, &dayStartAt, &weekStartAt); err != nil {
		t.Fatal(err)
	}
	if initialEquity != 12345 || peak != 12345 || dayStart != 12345 || weekStart != 12345 {
		t.Fatalf("baselines not reset to equity: initial=%v peak=%v day=%v week=%v", initialEquity, peak, dayStart, weekStart)
	}
	if dayPnL != 0 || flowCursor != nil {
		t.Fatalf("day_pnl=%v flow_cursor=%v, want 0/nil", dayPnL, flowCursor)
	}
	if dayStartAt == nil || weekStartAt == nil || time.Since(dayStartAt.UTC()) > time.Minute || time.Since(weekStartAt.UTC()) > time.Minute {
		t.Fatalf("day/week start timestamps not reset: day=%v week=%v", dayStartAt, weekStartAt)
	}
}

func TestFlattenAllPositionsPersistsCostsAndRejectsMissingLedgerRow(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/positions":
			_, _ = w.Write([]byte(`{"positions":[{"ticket":42,"symbol":"XAUUSDm","type":0,"volume":1,"price_open":100,"sl":90,"tp":110,"profit":0}]}`))
		case "/close":
			_, _ = w.Write([]byte(`{"retcode":10009,"price":101}`))
		case "/deals":
			_, _ = w.Write([]byte(`{"deals":[
				{"ticket":1,"order":1,"symbol":"XAUUSDm","type":1,"entry":0,"volume":1,"position":42,"price":100,"profit":0,"commission":-1,"swap":0,"comment":""},
				{"ticket":2,"order":2,"symbol":"XAUUSDm","type":1,"entry":1,"volume":1,"position":42,"price":101,"profit":1,"commission":-1,"swap":0,"comment":""}
			]}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	gw := gateway.New(st.Pool, broker.NewFake(100))
	s := &Server{gw: gw, pool: st.Pool, market: market.New(srv.URL)}

	closed, errs := s.flattenAllPositions(ctx, "manual")
	if closed != 0 || len(errs) == 0 || !strings.Contains(strings.Join(errs, ";"), "record close") {
		t.Fatalf("missing ledger row: closed=%d errs=%v, want explicit record close error", closed, errs)
	}

	var wsID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('w', 'draft', 'flatten-hash', 'test', 'XAUUSD') RETURNING id`).Scan(&wsID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO positions (workspace_id, ticket, symbol, side, volume, open_price, sl, initial_sl, tp,
			contract_size, tick_size, tick_value)
		VALUES ($1, '42', 'XAUUSDm', 'buy', 1, 100, 90, 90, 110, 100, 0.01, 1)`, wsID); err != nil {
		t.Fatal(err)
	}
	closed, errs = s.flattenAllPositions(ctx, "manual")
	if closed != 1 || len(errs) != 0 {
		t.Fatalf("flatten with ledger row: closed=%d errs=%v", closed, errs)
	}
	var commission, swap, pnl float64
	if err := st.Pool.QueryRow(ctx, `SELECT commission, swap, pnl FROM trades WHERE ticket = '42'`).Scan(&commission, &swap, &pnl); err != nil {
		t.Fatalf("load closed trade: %v", err)
	}
	if commission != -2 || swap != 0 || pnl != -1 {
		t.Fatalf("persisted costs commission=%v swap=%v pnl=%v, want -2/0/-1", commission, swap, pnl)
	}
	var open int
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&open); err != nil || open != 0 {
		t.Fatalf("positions remaining=%d err=%v", open, err)
	}
}

type atomicErrorBroker struct{ err error }

func (b atomicErrorBroker) Place(context.Context, broker.Order) (broker.Fill, error) {
	return broker.Fill{}, b.err
}

func TestAPIIntentReturns503ForUnknownOutcome(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity, balance, initial_equity,
			day_start_equity, day_start_at, week_start_equity, week_start_at, peak_equity, halted)
		VALUES (1, 'exness', 'hedging', 'USD', 10000, 10000, 10000, 10000, now(), 10000, now(), 10000, false)`); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO account_guardrails (account_id, allow_live, max_risk_pct, daily_dd_pct,
			weekly_dd_pct, kill_dd_pct, max_positions, max_consec_losses)
		VALUES (1, true, 1, 10, 20, 30, 1, 0)`); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO canonical_symbols (canonical, broker_symbol) VALUES ('XAUUSD', 'XAUUSDm')`); err != nil {
		t.Fatal(err)
	}
	var wsID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument, live_activated_at)
		VALUES ('live', 'live', 'api-intent-hash', 'test', 'XAUUSD', now()) RETURNING id`).Scan(&wsID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO workspace_configs (workspace_id, instrument, broker_symbol, timeframe,
			session_start_utc, session_end_utc, target_wr, target_rr, daily_dd_pct, strategy_family, params)
		VALUES ($1, 'XAUUSD', 'XAUUSDm', 'M15', '00:00', '00:00', 55, 2, 10, 'donchian-breakout', '{}'::jsonb)`, wsID); err != nil {
		t.Fatal(err)
	}
	gw := gateway.New(st.Pool, atomicErrorBroker{err: errors.New("bridge timeout after submit")})
	h := New(gw, st.Pool, nil, nil)
	body, _ := json.Marshal(map[string]any{
		"workspace_id": wsID, "idem_key": "api-unknown", "symbol": "XAUUSD",
		"side": "buy", "volume": 1, "risk_pct": 0.5, "sl": 90, "tp": 110,
	})
	req := httptest.NewRequest(http.MethodPost, "/api/intents", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("unknown intent HTTP status=%d body=%s, want 503", rec.Code, rec.Body.String())
	}
	var payload map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("decode response: %v", err)
	}
	if payload["state"] != "unknown" || payload["reason"] == "" {
		t.Fatalf("unknown intent response = %v", payload)
	}
}

func TestResumeRejectsCallerControlledSourceWithoutChangingHalt(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	ctx := context.Background()
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity, halted)
		VALUES (1, 'exness', 'hedging', 'USD', 10000, true)`); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO halts (reason, source) VALUES ('breaker', 'account-sync')`); err != nil {
		t.Fatal(err)
	}
	h := New(nil, st.Pool, nil, nil)
	req := httptest.NewRequest(http.MethodPost, "/api/resume", bytes.NewBufferString(`{"source":"account-sync"}`))
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("non-admin resume source status=%d body=%s", rec.Code, rec.Body.String())
	}
	var halted bool
	if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil {
		t.Fatal(err)
	}
	if !halted {
		t.Fatal("non-admin resume cleared account halt")
	}
	var active int
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM halts WHERE cleared_at IS NULL`).Scan(&active); err != nil {
		t.Fatal(err)
	}
	if active != 1 {
		t.Fatalf("active halts = %d, want 1", active)
	}
	req = httptest.NewRequest(http.MethodPost, "/api/resume", bytes.NewBufferString(`{"source":"account-sync"}`))
	req.Header.Set("X-Admin-Token", "secret-human-token")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("admin resume status=%d body=%s", rec.Code, rec.Body.String())
	}
	if err := st.Pool.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil {
		t.Fatal(err)
	}
	if halted {
		t.Fatal("admin resume did not clear halt")
	}
}

func TestCanonicalRefreshReturnsPartialResultsAfterCommit(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	ctx := context.Background()
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO canonical_symbols (canonical, broker_symbol, manual)
		VALUES ('BTCUSD', 'BTCUSDm', false), ('USTEC', 'USTECm', false), ('XAUUSD', 'XAUUSDm', false)`); err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/symbols":
			_, _ = w.Write([]byte(`{"symbols":[{"name":"XAUUSDm","description":"Gold vs US Dollar"}]}`))
		case "/symbol":
			if r.URL.Query().Get("name") != "XAUUSDm" {
				http.NotFound(w, r)
				return
			}
			_, _ = w.Write([]byte(`{"name":"XAUUSDm","description":"Gold vs US Dollar","contract_size":100,"tick_size":0.01,"tick_value":1,"volume_min":0.01,"volume_max":100,"volume_step":0.01,"digits":2}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	h := New(gateway.New(st.Pool, broker.NewFake(100)), st.Pool, market.New(srv.URL), nil)
	req := httptest.NewRequest(http.MethodPost, "/api/canonical-symbols/refresh", bytes.NewBufferString(`{}`))
	req.Header.Set("X-Admin-Token", "secret-human-token")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("partial refresh status = %d body=%s, want 200", rec.Code, rec.Body.String())
	}
	var body struct {
		Symbols    []map[string]any `json:"symbols"`
		Unresolved []string         `json:"unresolved"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatal(err)
	}
	if len(body.Symbols) != 3 || len(body.Unresolved) != 2 {
		t.Fatalf("partial refresh payload = %+v, want 3 symbols and 2 unresolved", body)
	}
}

func TestCanonicalClearManualReturnsPartialResultsAfterCommit(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	ctx := context.Background()
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO canonical_symbols (canonical, broker_symbol, manual)
		VALUES ('BTCUSD', 'BTCUSDm', false), ('USTEC', 'USTECm', false), ('XAUUSD', 'XAUUSDm', true)`); err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/symbols":
			_, _ = w.Write([]byte(`{"symbols":[{"name":"XAUUSDm","description":"Gold vs US Dollar"}]}`))
		case "/symbol":
			_, _ = w.Write([]byte(`{"name":"XAUUSDm","description":"Gold vs US Dollar","contract_size":100,"tick_size":0.01,"tick_value":1,"volume_min":0.01,"volume_max":100,"volume_step":0.01,"digits":2}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	h := New(gateway.New(st.Pool, broker.NewFake(100)), st.Pool, market.New(srv.URL), nil)
	req := httptest.NewRequest(http.MethodPost, "/api/canonical-symbols/XAUUSD", bytes.NewBufferString(`{"broker_symbol":""}`))
	req.Header.Set("X-Admin-Token", "secret-human-token")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("clear manual status = %d body=%s, want 200", rec.Code, rec.Body.String())
	}
	var body struct {
		Unresolved []string `json:"unresolved"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatal(err)
	}
	if len(body.Unresolved) != 2 {
		t.Fatalf("clear manual unresolved = %v, want 2 entries", body.Unresolved)
	}
	var manual bool
	if err := st.Pool.QueryRow(ctx, `SELECT manual FROM canonical_symbols WHERE canonical = 'XAUUSD'`).Scan(&manual); err != nil {
		t.Fatal(err)
	}
	if manual {
		t.Fatal("manual flag still true after ClearManual succeeded")
	}
}

func TestBarsAllowsTwoWeekHistoryLimit(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	h := New(gateway.New(st.Pool, broker.NewFake(100)), st.Pool, nil, nil)
	req := httptest.NewRequest(http.MethodGet, "/api/bars?symbol=OTHERX&timeframe=M1&limit=20000", nil)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("bars limit=20000 status = %d body=%s, want 200", rec.Code, rec.Body.String())
	}
	req = httptest.NewRequest(http.MethodGet, "/api/bars?symbol=OTHERX&timeframe=M1&limit=20001", nil)
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("bars limit=20001 status = %d, want 400", rec.Code)
	}
}
