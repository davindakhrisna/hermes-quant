package api

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/testpg"
)

func TestResolveUnknownIntentFilledClosedAndWindowedNoFill(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")

	now := time.Now().UTC().Truncate(time.Second)
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity, day_start_at)
		VALUES (1, 'fundednext', 'hedging', 'USD', 4731.81, $1)`, now.Add(-2*time.Hour)); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO account_guardrails (account_id, allow_live, execution_mode)
		VALUES (1, true, 'full')`); err != nil {
		t.Fatal(err)
	}
	var wsID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('live-ustec', 'live', 'hash-res-1', 'admin', 'USTEC') RETURNING id`).Scan(&wsID); err != nil {
		t.Fatal(err)
	}

	intentCreated := now.Add(-1 * time.Hour)
	var intentFilledID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO intents (workspace_id, idem_key, state, payload, created_at)
		VALUES ($1, 'late-filled-1', 'unknown',
			jsonb_build_object('workspace_id', $1::bigint, 'symbol', 'NDX100', 'side', 'sell', 'risk_pct', 1, 'sl', 28037.5, 'tp', 27664.71),
			$2)
		RETURNING id`, wsID, intentCreated).Scan(&intentFilledID); err != nil {
		t.Fatal(err)
	}
	var intentNoFillID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO intents (workspace_id, idem_key, state, payload, created_at)
		VALUES ($1, 'no-fill-1', 'unknown',
			jsonb_build_object('workspace_id', $1::bigint, 'symbol', 'NDX100', 'side', 'sell', 'risk_pct', 1, 'sl', 28050.0, 'tp', 27700.0),
			$2)
		RETURNING id`, wsID, now.Add(-4*time.Hour)).Scan(&intentNoFillID); err != nil {
		t.Fatal(err)
	}

	entryTime := intentCreated.Add(4 * time.Second).Unix()
	exitTime := intentCreated.Add(3 * time.Minute).Unix()
	dealsJSON := fmt.Sprintf(`{"deals":[
		{"ticket":203291893,"order":218302946,"position":218302946,"symbol":"NDX100","type":1,"entry":0,"volume":0.03,"price":27914.72,"profit":0,"commission":0,"swap":0,"time":%d},
		{"ticket":203292047,"order":218303124,"position":218302946,"symbol":"NDX100","type":0,"entry":1,"volume":0.03,"price":27903.16,"profit":3.47,"commission":0,"swap":0,"time":%d}
	]}`, entryTime, exitTime)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/positions":
			_, _ = w.Write([]byte(`{"positions":[]}`))
		case "/deals":
			_, _ = w.Write([]byte(dealsJSON))
		case "/symbol":
			_, _ = w.Write([]byte(`{"name":"NDX100","contract_size":10,"tick_size":0.01,"tick_value":0.1,"volume_min":0.01,"volume_max":40,"volume_step":0.01,"digits":2}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	gw := gateway.New(st.Pool, broker.NewFake(27900))
	h := New(gw, st.Pool, market.New(srv.URL), nil)

	// 1) Both flags true must fail with 400.
	reqBad := httptest.NewRequest(http.MethodPost, fmt.Sprintf("/api/intents/%d/resolve-unknown", intentFilledID),
		bytes.NewBufferString(`{"confirm_no_fill":true,"confirm_filled_closed":true,"note":"invalid"}`))
	reqBad.Header.Set("X-Admin-Token", "secret-human-token")
	recBad := httptest.NewRecorder()
	h.ServeHTTP(recBad, reqBad)
	if recBad.Code != http.StatusBadRequest {
		t.Fatalf("both flags true: got %d, want 400 (%s)", recBad.Code, recBad.Body.String())
	}

	// 2) confirm_no_fill on intentFilledID must fail with 409 because unrecorded deal exists in window.
	reqConflict := httptest.NewRequest(http.MethodPost, fmt.Sprintf("/api/intents/%d/resolve-unknown", intentFilledID),
		bytes.NewBufferString(`{"confirm_no_fill":true,"note":"wrong mode"}`))
	reqConflict.Header.Set("X-Admin-Token", "secret-human-token")
	recConflict := httptest.NewRecorder()
	h.ServeHTTP(recConflict, reqConflict)
	if recConflict.Code != http.StatusConflict {
		t.Fatalf("confirm_no_fill with matching deal: got %d, want 409 (%s)", recConflict.Code, recConflict.Body.String())
	}

	// 3) confirm_filled_closed on intentFilledID succeeds and records fill + trade.
	reqFill := httptest.NewRequest(http.MethodPost, fmt.Sprintf("/api/intents/%d/resolve-unknown", intentFilledID),
		bytes.NewBufferString(`{"confirm_filled_closed":true,"note":"reconciled late broker fill 218302946"}`))
	reqFill.Header.Set("X-Admin-Token", "secret-human-token")
	recFill := httptest.NewRecorder()
	h.ServeHTTP(recFill, reqFill)
	if recFill.Code != http.StatusOK {
		t.Fatalf("confirm_filled_closed: got %d, want 200 (%s)", recFill.Code, recFill.Body.String())
	}
	var resp map[string]any
	if err := json.Unmarshal(recFill.Body.Bytes(), &resp); err != nil {
		t.Fatal(err)
	}
	if resp["state"] != "filled" || resp["ticket"] != "218302946" {
		t.Fatalf("unexpected resolve response: %v", resp)
	}
	var tradeCount int
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM trades WHERE ticket = '218302946' AND exit_reason = 'reconciled-late-fill'`).Scan(&tradeCount); err != nil || tradeCount != 1 {
		t.Fatalf("reconciled trade count = %d (err=%v), want 1", tradeCount, err)
	}

	// 4) confirm_no_fill on older intentNoFillID succeeds because deal 218302946 is outside its 30m window (and already recorded).
	reqNoFill := httptest.NewRequest(http.MethodPost, fmt.Sprintf("/api/intents/%d/resolve-unknown", intentNoFillID),
		bytes.NewBufferString(`{"confirm_no_fill":true,"note":"verified no fill"}`))
	reqNoFill.Header.Set("X-Admin-Token", "secret-human-token")
	recNoFill := httptest.NewRecorder()
	h.ServeHTTP(recNoFill, reqNoFill)
	if recNoFill.Code != http.StatusOK {
		t.Fatalf("confirm_no_fill outside window: got %d, want 200 (%s)", recNoFill.Code, recNoFill.Body.String())
	}
}

func TestResolveUnknownAmbiguousDealsDisambiguationAndCentAccount(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")

	now := time.Now().UTC().Truncate(time.Second)
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity, day_start_at)
		VALUES (1, 'exness', 'hedging', 'USC', 50000, $1)`, now.Add(-2*time.Hour)); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO account_guardrails (account_id, allow_live, execution_mode)
		VALUES (1, true, 'full')`); err != nil {
		t.Fatal(err)
	}
	var wsID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('cent-ustec', 'live', 'hash-cent-res', 'admin', 'USTEC') RETURNING id`).Scan(&wsID); err != nil {
		t.Fatal(err)
	}
	intentCreated := now.Add(-30 * time.Minute)
	var intentID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO intents (workspace_id, idem_key, state, payload, created_at)
		VALUES ($1, 'cent-ambig', 'unknown',
			jsonb_build_object('workspace_id', $1::bigint, 'symbol', 'USTEC.c', 'side', 'buy', 'risk_pct', 1, 'sl', 27800.0, 'tp', 28100.0),
			$2)
		RETURNING id`, wsID, intentCreated).Scan(&intentID); err != nil {
		t.Fatal(err)
	}
	t1 := intentCreated.Add(10 * time.Second).Unix()
	t2 := intentCreated.Add(20 * time.Second).Unix()
	tExit := intentCreated.Add(2 * time.Minute).Unix()
	dealsJSON := fmt.Sprintf(`{"deals":[
		{"ticket":101,"order":5001,"position":5001,"symbol":"USTEC.c","type":0,"entry":0,"volume":0.10,"price":27900.0,"profit":0,"commission":0,"swap":0,"time":%d},
		{"ticket":102,"order":5002,"position":5002,"symbol":"USTEC.c","type":0,"entry":0,"volume":0.10,"price":27905.0,"profit":0,"commission":0,"swap":0,"time":%d},
		{"ticket":103,"order":5003,"position":5002,"symbol":"USTEC.c","type":1,"entry":1,"volume":0.10,"price":27955.0,"profit":5.0,"commission":-0.2,"swap":0,"time":%d}
	]}`, t1, t2, tExit)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/positions":
			_, _ = w.Write([]byte(`{"positions":[]}`))
		case "/deals":
			_, _ = w.Write([]byte(dealsJSON))
		case "/symbol":
			_, _ = w.Write([]byte(`{"name":"USTEC.c","contract_size":1,"tick_size":0.01,"tick_value":0.001,"volume_min":0.01,"volume_max":100,"volume_step":0.01,"digits":2}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	gw := gateway.New(st.Pool, broker.NewFake(27900))
	h := New(gw, st.Pool, market.New(srv.URL), nil)

	// Without ticket: ambiguous 2 matching entry deals must fail closed with 409.
	reqAmbig := httptest.NewRequest(http.MethodPost, fmt.Sprintf("/api/intents/%d/resolve-unknown", intentID),
		bytes.NewBufferString(`{"confirm_filled_closed":true,"note":"ambiguous check"}`))
	reqAmbig.Header.Set("X-Admin-Token", "secret-human-token")
	recAmbig := httptest.NewRecorder()
	h.ServeHTTP(recAmbig, reqAmbig)
	if recAmbig.Code != http.StatusConflict {
		t.Fatalf("ambiguous deals without ticket: got %d, want 409 (%s)", recAmbig.Code, recAmbig.Body.String())
	}

	// With explicit ticket 5002: succeeds on cent account fixture.
	reqPick := httptest.NewRequest(http.MethodPost, fmt.Sprintf("/api/intents/%d/resolve-unknown", intentID),
		bytes.NewBufferString(`{"confirm_filled_closed":true,"ticket":5002,"note":"verified ticket 5002 on cent account"}`))
	reqPick.Header.Set("X-Admin-Token", "secret-human-token")
	recPick := httptest.NewRecorder()
	h.ServeHTTP(recPick, reqPick)
	if recPick.Code != http.StatusOK {
		t.Fatalf("disambiguated cent resolve: got %d, want 200 (%s)", recPick.Code, recPick.Body.String())
	}
}

func TestHaltEndpointRecordsHaltExitReasonInsteadOfSLTP(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()

	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity)
		VALUES (1, 'fundednext', 'hedging', 'USD', 4731.81)`); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO account_guardrails (account_id, allow_live, execution_mode)
		VALUES (1, true, 'full')`); err != nil {
		t.Fatal(err)
	}
	var wsID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('live-halt-test', 'live', 'hash-halt-test', 'admin', 'USTEC') RETURNING id`).Scan(&wsID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO positions (workspace_id, ticket, symbol, side, volume, open_price, sl, initial_sl, tp, contract_size, tick_size, tick_value)
		VALUES ($1, '99001', 'NDX100', 'sell', 0.05, 27972.17, 28054.17, 28054.17, 27811.38, 10, 0.01, 0.1)`, wsID); err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/positions":
			_, _ = w.Write([]byte(`{"positions":[{"ticket":99001,"symbol":"NDX100","type":1,"volume":0.05,"price_open":27972.17,"sl":28054.17,"tp":27811.38,"profit":2.82}]}`))
		case "/close":
			_, _ = w.Write([]byte(`{"price":27966.53,"retcode":10009}`))
		case "/deals":
			_, _ = w.Write([]byte(`{"deals":[{"ticket":501,"order":501,"position":99001,"symbol":"NDX100","type":0,"entry":1,"volume":0.05,"price":27966.53,"profit":2.82,"commission":0,"swap":0,"time":1798112918}]}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	gw := gateway.New(st.Pool, broker.NewFake(27966.53))
	h := New(gw, st.Pool, market.New(srv.URL), nil)
	req := httptest.NewRequest(http.MethodPost, "/api/halt",
		bytes.NewBufferString(`{"reason":"Core PCE blackout","source":"news"}`))
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("POST /api/halt: got %d, want 200 (%s)", rec.Code, rec.Body.String())
	}
	var exitReason string
	if err := st.Pool.QueryRow(ctx, `SELECT exit_reason FROM trades WHERE ticket = '99001'`).Scan(&exitReason); err != nil {
		t.Fatalf("expected recorded trade for 99001: %v", err)
	}
	if exitReason != "halt:news" {
		t.Fatalf("exit_reason = %q, want halt:news", exitReason)
	}
}
