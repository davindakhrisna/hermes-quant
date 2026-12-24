package gateway

import (
	"context"
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/store"
	"hermes-quant/core/internal/testpg"
)

type testBroker struct {
	place func(context.Context, broker.Order) (broker.Fill, error)
	close func(context.Context, string) (float64, error)
}

func (b *testBroker) Place(ctx context.Context, order broker.Order) (broker.Fill, error) {
	return b.place(ctx, order)
}

func (b *testBroker) Close(ctx context.Context, ticket string) (float64, error) {
	if b.close == nil {
		return 0, errors.New("unexpected close")
	}
	return b.close(ctx, ticket)
}

var hashSeq int

func uniqueHash(prefix string) string {
	hashSeq++
	return fmt.Sprintf("%s-%d", prefix, hashSeq)
}

func resetGW(t *testing.T, st *store.Store, b broker.Broker) *Gateway {
	t.Helper()
	testpg.Reset(t, st)
	if b == nil {
		b = broker.NewFake(100)
	}
	gw := New(st.Pool, b)
	if err := gw.SeedAccount(context.Background(), 10000, "hedging"); err != nil {
		t.Fatalf("SeedAccount: %v", err)
	}
	return gw
}

func mustExec(t *testing.T, pool *pgxpool.Pool, sql string, args ...any) {
	t.Helper()
	if _, err := pool.Exec(context.Background(), sql, args...); err != nil {
		t.Fatalf("exec %q: %v", sql, err)
	}
}

func seedLiveAccount(t *testing.T, pool *pgxpool.Pool) {
	t.Helper()
	mustExec(t, pool, `UPDATE account_guardrails SET allow_live = true, max_risk_pct = 1, daily_dd_pct = 10,
		max_positions = 1, max_consec_losses = 0, no_weekend_holding = false, no_overnight_holding = false
		WHERE account_id = 1`)
	mustExec(t, pool, `UPDATE accounts SET equity = 10000, balance = 10000, initial_equity = 10000,
		day_start_equity = 10000, day_start_at = now(), week_start_equity = 10000,
		week_start_at = now(), peak_equity = 10000, day_pnl = 0, halted = false WHERE id = 1`)
}

func setupLiveWorkspace(t *testing.T, pool *pgxpool.Pool, instrument, symbol string) int64 {
	t.Helper()
	seedLiveAccount(t, pool)
	ctx := context.Background()
	var id int64
	if err := pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument, live_activated_at)
		VALUES ($1, 'live', $2, 'test', $3, now()) RETURNING id`,
		"live-"+instrument, uniqueHash("live-"+instrument), instrument).Scan(&id); err != nil {
		t.Fatalf("insert live workspace: %v", err)
	}
	mustExec(t, pool, `
		INSERT INTO workspace_configs
			(workspace_id, instrument, broker_symbol, timeframe, session_start_utc, session_end_utc,
			 target_wr, target_rr, daily_dd_pct, strategy_family, params)
		VALUES ($1, $2, $3, 'M15', '00:00', '00:00', 55, 2, 10, 'donchian-breakout', '{}'::jsonb)`,
		id, instrument, symbol)
	return id
}

func setupDraftWorkspace(t *testing.T, pool *pgxpool.Pool, instrument, symbol, status string) int64 {
	t.Helper()
	ctx := context.Background()
	var id int64
	if err := pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ($1, $2, $3, 'test', $4) RETURNING id`,
		status+"-"+instrument, status, uniqueHash(status+"-"+instrument), instrument).Scan(&id); err != nil {
		t.Fatalf("insert draft workspace: %v", err)
	}
	mustExec(t, pool, `
		INSERT INTO workspace_configs
			(workspace_id, instrument, broker_symbol, timeframe, session_start_utc, session_end_utc,
			 target_wr, target_rr, daily_dd_pct, strategy_family, params)
		VALUES ($1, $2, $3, 'M15', '00:00', '00:00', 55, 2, 10, 'donchian-breakout', '{}'::jsonb)`,
		id, instrument, symbol)
	return id
}

func seedReplayCursor(t *testing.T, pool *pgxpool.Pool, symbol, timeframe string, activeTestID any) {
	t.Helper()
	now := time.Now().UTC()
	mustExec(t, pool, `
		INSERT INTO replay_cursors (symbol, timeframe, replay_cursor_ts, realtime_cursor_ts, active_replay_test_id)
		VALUES ($1, $2, $3, $3, $4)
		ON CONFLICT (symbol, timeframe) DO UPDATE SET
		  replay_cursor_ts = EXCLUDED.replay_cursor_ts,
		  realtime_cursor_ts = EXCLUDED.realtime_cursor_ts,
		  active_replay_test_id = EXCLUDED.active_replay_test_id`,
		symbol, timeframe, now.Add(-24*time.Hour), activeTestID)
}

func seedPassedCandidate(t *testing.T, pool *pgxpool.Pool, instrument, symbol string, expectancy float64) int64 {
	t.Helper()
	wsID := setupDraftWorkspace(t, pool, instrument, symbol, "draft")
	now := time.Now().UTC()
	snapshot := `{"gate_target_trades":1,"gate_min_expectancy_r":0,"gate_min_profit_factor":0.1,"gate_max_drawdown_r":100,"gate_min_last50_r":-100}`
	var testID int64
	if err := pool.QueryRow(context.Background(), `
		INSERT INTO replay_tests
			(workspace_id, status, created_at, start_bar_ts, window_end_ts, finished_at,
			 metrics, profile_snapshot, profile_hash)
		VALUES ($1, 'passed', $2, $2, $3, $2, $4::jsonb, $5::jsonb, $6)
		RETURNING id`,
		wsID, now, now.Add(180*24*time.Hour),
		fmt.Sprintf(`{"expectancy_r":%.2f}`, expectancy), snapshot, uniqueHash("profile")).Scan(&testID); err != nil {
		t.Fatalf("insert passed replay test: %v", err)
	}
	mustExec(t, pool, `
		INSERT INTO replay_trades
			(replay_test_id, seq, symbol, side, volume, open_price, close_price, pnl,
			 r_multiple, gross_r_multiple, exit_reason, opened_at, closed_at)
		VALUES ($1, 1, $2, 'buy', 1, 100, 101, 1, 1, 1, 'tp', $3, $3)`,
		testID, symbol, now.Add(-time.Hour))
	return wsID
}

func TestGatewayIntegrationPlaceIntentPersistsRejectReasonAndIdempotency(t *testing.T) {
	st := testpg.Open(t)
	gw := resetGW(t, st, nil)
	ctx := context.Background()
	wsID := setupLiveWorkspace(t, st.Pool, "XAUUSD", "XAUUSDm")
	req := IntentRequest{
		WorkspaceID: wsID, IdemKey: "idem-paused", Symbol: "XAUUSDm",
		Side: "buy", Volume: 0.01, RiskPct: 0.5, SL: 90, TP: 110,
	}
	mustExec(t, st.Pool, `UPDATE workspaces SET paused_at = now(), pause_reason = 'rsi' WHERE id = $1`, wsID)
	res, err := gw.PlaceIntent(ctx, req)
	if err != nil || res.State != "rejected" || res.Reason != "workspace:paused" {
		t.Fatalf("paused PlaceIntent = %+v err=%v", res, err)
	}
	var state, reason string
	if err := st.Pool.QueryRow(ctx, `SELECT state, reject_reason FROM intents WHERE idem_key = $1`, req.IdemKey).Scan(&state, &reason); err != nil {
		t.Fatalf("load rejected intent: %v", err)
	}
	if state != "rejected" || reason != "workspace:paused" {
		t.Fatalf("persisted state=%q reason=%q", state, reason)
	}
	dup, err := gw.PlaceIntent(ctx, req)
	if err != nil || dup.State != "rejected" || dup.Reason != "workspace:paused" {
		t.Fatalf("duplicate rejected intent lost reason: %+v err=%v", dup, err)
	}
	changed := req
	changed.SL = 91
	if _, err := gw.PlaceIntent(ctx, changed); !errors.Is(err, ErrIntentConflict) {
		t.Fatalf("same idem key different payload: expected ErrIntentConflict, got %v", err)
	}

	mustExec(t, st.Pool, `UPDATE workspaces SET paused_at = NULL, pause_reason = '' WHERE id = $1`, wsID)
	mustExec(t, st.Pool, `UPDATE account_guardrails SET allow_live = false WHERE account_id = 1`)
	req.IdemKey = "idem-live-disabled"
	res, err = gw.PlaceIntent(ctx, req)
	if err != nil || res.State != "rejected" || res.Reason == "" {
		t.Fatalf("live-disabled PlaceIntent = %+v err=%v", res, err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT reject_reason FROM intents WHERE idem_key = $1`, req.IdemKey).Scan(&reason); err != nil || reason != res.Reason {
		t.Fatalf("live-disabled reason persistence mismatch: %q vs %q err=%v", reason, res.Reason, err)
	}

	mustExec(t, st.Pool, `UPDATE account_guardrails SET allow_live = true WHERE account_id = 1`)
	mustExec(t, st.Pool, `UPDATE accounts SET halted = true WHERE id = 1`)
	req.IdemKey = "idem-halted"
	res, err = gw.PlaceIntent(ctx, req)
	if err != nil || res.State != "rejected" || res.Reason != "account:halted" {
		t.Fatalf("halted PlaceIntent = %+v err=%v", res, err)
	}
	mustExec(t, st.Pool, `UPDATE accounts SET halted = false WHERE id = 1`)

	req.IdemKey = "idem-symbol"
	req.Symbol = "BTCUSDm"
	res, err = gw.PlaceIntent(ctx, req)
	if err != nil || res.State != "rejected" || len(res.Reason) == 0 {
		t.Fatalf("symbol mismatch PlaceIntent = %+v err=%v", res, err)
	}
	req.Symbol = "XAUUSDm"

	mustExec(t, st.Pool, `
		INSERT INTO positions (workspace_id, ticket, symbol, side, volume)
		VALUES ($1, 'pos-1', 'XAUUSDm', 'buy', 0.01)`, wsID)
	req.IdemKey = "idem-maxpos"
	res, err = gw.PlaceIntent(ctx, req)
	if err != nil || res.State != "rejected" || res.Reason != "risk:max-positions" {
		t.Fatalf("max positions PlaceIntent = %+v err=%v", res, err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT reject_reason FROM intents WHERE idem_key = $1`, req.IdemKey).Scan(&reason); err != nil || reason != "risk:max-positions" {
		t.Fatalf("risk reject reason = %q err=%v", reason, err)
	}
}

func TestGatewayIntegrationPlaceIntentBrokerContractAndResolution(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()
	baseReq := func(wsID int64, key string) IntentRequest {
		return IntentRequest{
			WorkspaceID: wsID, IdemKey: key, Symbol: "XAUUSDm",
			Side: "buy", Volume: 0.01, RiskPct: 0.5, SL: 90, TP: 110,
		}
	}

	t.Run("definite rejection", func(t *testing.T) {
		gw := resetGW(t, st, &testBroker{place: func(context.Context, broker.Order) (broker.Fill, error) {
			return broker.Fill{}, &broker.RejectionError{Reason: "Invalid stops"}
		}})
		wsID := setupLiveWorkspace(t, st.Pool, "XAUUSD", "XAUUSDm")
		req := baseReq(wsID, "idem-rej")
		res, err := gw.PlaceIntent(ctx, req)
		if err != nil || res.State != "rejected" || res.Reason != "Invalid stops" {
			t.Fatalf("rejected broker result = %+v err=%v", res, err)
		}
		var reason string
		if err := st.Pool.QueryRow(ctx, `SELECT reject_reason FROM intents WHERE idem_key = $1`, req.IdemKey).Scan(&reason); err != nil || reason != "Invalid stops" {
			t.Fatalf("persisted reason = %q err=%v", reason, err)
		}
		dup, err := gw.PlaceIntent(ctx, req)
		if err != nil || dup.State != "rejected" || dup.Reason != "Invalid stops" {
			t.Fatalf("duplicate result = %+v err=%v", dup, err)
		}
	})

	t.Run("ambiguous outcome and resolve unknown", func(t *testing.T) {
		gw := resetGW(t, st, &testBroker{place: func(context.Context, broker.Order) (broker.Fill, error) {
			return broker.Fill{}, errors.New("bridge timeout after submit")
		}})
		wsID := setupLiveWorkspace(t, st.Pool, "XAUUSD", "XAUUSDm")
		req := baseReq(wsID, "idem-unknown")
		res, err := gw.PlaceIntent(ctx, req)
		if err != nil || res.State != "unknown" || res.Reason == "" {
			t.Fatalf("ambiguous broker result = %+v err=%v", res, err)
		}
		var id int64
		var state, reason string
		if err := st.Pool.QueryRow(ctx, `SELECT id, state, reject_reason FROM intents WHERE idem_key = $1`, req.IdemKey).Scan(&id, &state, &reason); err != nil {
			t.Fatalf("load unknown intent: %v", err)
		}
		if state != "unknown" || reason == "" {
			t.Fatalf("persisted unknown state=%q reason=%q", state, reason)
		}
		dup, err := gw.PlaceIntent(ctx, req)
		if err != nil || dup.State != "unknown" || dup.Reason != reason {
			t.Fatalf("duplicate unknown result = %+v err=%v", dup, err)
		}

		mustExec(t, st.Pool, `
			INSERT INTO positions (workspace_id, ticket, symbol, side, volume)
			VALUES ($1, 'blocker', 'XAUUSDm', 'buy', 0.01)`, wsID)
		if err := gw.ResolveUnknownIntent(ctx, id, "verified no fill"); !errors.Is(err, ErrNotFlat) {
			t.Fatalf("resolve with DB position: expected ErrNotFlat, got %v", err)
		}
		mustExec(t, st.Pool, `DELETE FROM positions WHERE ticket = 'blocker'`)
		mustExec(t, st.Pool, `
			INSERT INTO fills (intent_id, ticket, price, volume) VALUES ($1, 'fill-1', 100, 0.01)`, id)
		if err := gw.ResolveUnknownIntent(ctx, id, "verified no fill"); !errors.Is(err, ErrNotFlat) {
			t.Fatalf("resolve with DB fills: expected ErrNotFlat, got %v", err)
		}
		mustExec(t, st.Pool, `DELETE FROM fills WHERE intent_id = $1`, id)
		if err := gw.ResolveUnknownIntent(ctx, id, "verified no fill"); err != nil {
			t.Fatalf("resolve unknown after flat verification: %v", err)
		}
		var note string
		if err := st.Pool.QueryRow(ctx, `SELECT state, resolution_note, reject_reason FROM intents WHERE id = $1`, id).Scan(&state, &note, &reason); err != nil {
			t.Fatalf("load resolved intent: %v", err)
		}
		if state != "rejected" || note != "verified no fill" || reason != "verified no fill" {
			t.Fatalf("resolved intent state=%q note=%q reason=%q", state, note, reason)
		}
	})
}

func TestGatewayIntegrationPlaceIntentPostFillGuardFlattens(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()
	cases := []struct {
		name      string
		mutateSQL string
		wantPart  string
	}{
		{"paused during broker call", `UPDATE workspaces SET paused_at = now(), pause_reason = 'race' WHERE status = 'live'`, "workspace:paused after fill"},
		{"halted during broker call", `UPDATE accounts SET halted = true WHERE id = 1`, "account:halted after fill"},
		{"live disabled during broker call", `UPDATE account_guardrails SET allow_live = false WHERE account_id = 1`, "live trading disabled after fill"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			var closeCalls int
			var closedTicket string
			b := &testBroker{
				place: func(ctx context.Context, _ broker.Order) (broker.Fill, error) {
					mustExec(t, st.Pool, tc.mutateSQL)
					return broker.Fill{Ticket: "777", Price: 100}, nil
				},
				close: func(ctx context.Context, ticket string) (float64, error) {
					deadline, ok := ctx.Deadline()
					if !ok || time.Until(deadline) < 20*time.Second {
						t.Errorf("emergency close deadline = %v ok=%v, want >=20s broker budget", deadline, ok)
					}
					closeCalls++
					closedTicket = ticket
					return 99, nil
				},
			}
			gw := resetGW(t, st, b)
			gw.SetPositionCosts(func(ctx context.Context, _ int64, _ int) (market.PositionCosts, error) {
				deadline, ok := ctx.Deadline()
				if !ok || time.Until(deadline) < 20*time.Second {
					t.Errorf("emergency close costs deadline = %v ok=%v, want >=20s broker budget", deadline, ok)
				}
				return market.PositionCosts{HasExit: true, Profit: 50, Commission: -1, Swap: 0}, nil
			})
			wsID := setupLiveWorkspace(t, st.Pool, "XAUUSD", "XAUUSDm")
			req := IntentRequest{
				WorkspaceID: wsID, IdemKey: "idem-race-" + tc.name, Symbol: "XAUUSDm",
				Side: "buy", Volume: 0.01, RiskPct: 0.5, SL: 90, TP: 110,
				ContractSize: 100, TickSize: 0.01, TickValue: 1,
			}
			res, err := gw.PlaceIntent(ctx, req)
			if err != nil || res.State != "rejected" || res.Reason != tc.wantPart {
				t.Fatalf("post-fill guard result = %+v err=%v", res, err)
			}
			if closeCalls != 1 || closedTicket != "777" {
				t.Fatalf("emergency close calls=%d ticket=%q, want 1/777", closeCalls, closedTicket)
			}
			var state, reason string
			if err := st.Pool.QueryRow(ctx, `SELECT state, reject_reason FROM intents WHERE idem_key = $1`, req.IdemKey).Scan(&state, &reason); err != nil {
				t.Fatalf("load intent: %v", err)
			}
			if state != "rejected" || reason != tc.wantPart {
				t.Fatalf("intent state=%q reason=%q, want rejected/%q", state, reason, tc.wantPart)
			}
			var positions, fills, trades int
			if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&positions); err != nil {
				t.Fatal(err)
			}
			if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM fills`).Scan(&fills); err != nil {
				t.Fatal(err)
			}
			if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM trades WHERE exit_reason = 'post_fill_guard'`).Scan(&trades); err != nil {
				t.Fatal(err)
			}
			if positions != 0 || fills != 1 || trades != 1 {
				t.Fatalf("post-fill ledger positions=%d fills=%d trades=%d, want 0/1/1", positions, fills, trades)
			}
		})
	}
}

func createActivationReadyDraft(t *testing.T, pool *pgxpool.Pool, instrument, symbol string) int64 {
	t.Helper()
	seedLiveAccount(t, pool)
	mustExec(t, pool, `UPDATE account_guardrails SET gate_target_trades = 1, gate_min_expectancy_r = 0,
		gate_min_profit_factor = 0.1, gate_max_drawdown_r = 100, gate_min_last50_r = -0.5 WHERE account_id = 1`)
	wsID := setupDraftWorkspace(t, pool, instrument, symbol, "draft")
	now := time.Now().UTC()
	mustExec(t, pool, `
		INSERT INTO trades (workspace_id, ticket, symbol, side, volume, open_price, close_price,
			pnl, r_multiple, exit_reason, opened_at, closed_at)
		VALUES ($1, $2, $3, 'buy', 1, 100, 101, 1, 1, 'tp', $4, $4)`,
		wsID, uniqueHash("ticket"), symbol, now)
	seedReplayCursor(t, pool, symbol, "M15", nil)
	return wsID
}

func TestGatewayIntegrationActivateStartsPaperTrackAndChecksBrokerFlat(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()
	t.Run("activation starts paper track", func(t *testing.T) {
		gw := resetGW(t, st, nil)
		wsID := createActivationReadyDraft(t, st.Pool, "XAUUSD", "XAUUSDm")
		if err := gw.Activate(ctx, wsID); err != nil {
			t.Fatalf("Activate: %v", err)
		}
		var status string
		if err := st.Pool.QueryRow(ctx, `SELECT status FROM workspaces WHERE id = $1`, wsID).Scan(&status); err != nil || status != "live" {
			t.Fatalf("workspace status=%q err=%v", status, err)
		}
		var tracks int
		if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM paper_tracks WHERE workspace_id = $1 AND status = 'running'`, wsID).Scan(&tracks); err != nil {
			t.Fatal(err)
		}
		if tracks != 1 {
			t.Fatalf("running paper tracks = %d, want 1 after manual activation", tracks)
		}
	})
	t.Run("broker open positions fail closed", func(t *testing.T) {
		gw := resetGW(t, st, nil)
		wsID := createActivationReadyDraft(t, st.Pool, "XAUUSD", "XAUUSDm")
		gw.SetBrokerPositionCounter(func(context.Context) (int, error) { return 1, nil })
		if err := gw.Activate(ctx, wsID); !errors.Is(err, ErrNotFlat) {
			t.Fatalf("expected ErrNotFlat with broker position, got %v", err)
		}
	})
	t.Run("broker position check error fails closed", func(t *testing.T) {
		gw := resetGW(t, st, nil)
		wsID := createActivationReadyDraft(t, st.Pool, "XAUUSD", "XAUUSDm")
		gw.SetBrokerPositionCounter(func(context.Context) (int, error) { return 0, errors.New("bridge down") })
		if err := gw.Activate(ctx, wsID); err == nil {
			t.Fatal("expected Activate to fail closed on broker position check error")
		}
	})
}

func TestGatewayIntegrationTryAutoPromoteSkipsBlockedCandidate(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()
	t.Run("pending unknown intent blocks live candidate but not parallel slot", func(t *testing.T) {
		gw := resetGW(t, st, nil)
		seedLiveAccount(t, st.Pool)
		liveID := setupLiveWorkspace(t, st.Pool, "USTEC", "USTECm")
		mustExec(t, st.Pool, `
			INSERT INTO intents (workspace_id, idem_key, state, payload)
			VALUES ($1, 'pending-unknown', 'unknown', '{}'::jsonb)`, liveID)
		seedReplayCursor(t, st.Pool, "USTECm", "M15", nil)
		blockedWS := seedPassedCandidate(t, st.Pool, "USTEC", "USTECm", 9)
		parallelWS := seedPassedCandidate(t, st.Pool, "XAUUSD", "XAUUSDm", 1)
		seedReplayCursor(t, st.Pool, "XAUUSDm", "M15", nil)
		promoted, err := gw.TryAutoPromote(ctx)
		if err != nil || !promoted {
			t.Fatalf("TryAutoPromote = %v/%v, want promoted parallel candidate", promoted, err)
		}
		var blockedStatus, parallelStatus string
		if err := st.Pool.QueryRow(ctx, `SELECT status FROM workspaces WHERE id = $1`, blockedWS).Scan(&blockedStatus); err != nil {
			t.Fatal(err)
		}
		if err := st.Pool.QueryRow(ctx, `SELECT status FROM workspaces WHERE id = $1`, parallelWS).Scan(&parallelStatus); err != nil {
			t.Fatal(err)
		}
		if blockedStatus != "draft" {
			t.Fatalf("blocked candidate status = %q, want draft", blockedStatus)
		}
		if parallelStatus != "paper" && parallelStatus != "live" {
			t.Fatalf("parallel candidate status = %q, want paper/live", parallelStatus)
		}
		var passed int
		if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM replay_tests rt JOIN workspaces w ON w.id = rt.workspace_id WHERE w.id = $1 AND rt.status = 'passed'`, blockedWS).Scan(&passed); err != nil {
			t.Fatal(err)
		}
		if passed != 1 {
			t.Fatalf("blocked candidate passed tests = %d, want preserved", passed)
		}
	})
	t.Run("broker position check error fails closed", func(t *testing.T) {
		gw := resetGW(t, st, nil)
		seedLiveAccount(t, st.Pool)
		_ = setupLiveWorkspace(t, st.Pool, "USTEC", "USTECm")
		_ = seedPassedCandidate(t, st.Pool, "XAUUSD", "XAUUSDm", 1)
		seedReplayCursor(t, st.Pool, "XAUUSDm", "M15", nil)
		gw.SetBrokerPositionCounter(func(context.Context) (int, error) { return 0, errors.New("bridge down") })
		if _, err := gw.TryAutoPromote(ctx); err == nil {
			t.Fatal("expected TryAutoPromote to fail closed on broker position check error")
		}
	})
}

func TestGatewayIntegrationResumePausedLiveRequiresSixtyDays(t *testing.T) {
	st := testpg.Open(t)
	gw := resetGW(t, st, nil)
	ctx := context.Background()
	wsID := setupLiveWorkspace(t, st.Pool, "XAUUSD", "XAUUSDm")
	now := time.Now().UTC()
	mustExec(t, st.Pool, `UPDATE workspaces SET paused_at = $2, pause_reason = 'no candidate' WHERE id = $1`, wsID, now.Add(-59*24*time.Hour))
	mustExec(t, st.Pool, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('candidate', 'draft', $1, 'test', 'USTEC')`, uniqueHash("cand"))
	var draftID int64
	if err := st.Pool.QueryRow(ctx, `SELECT id FROM workspaces WHERE name = 'candidate'`).Scan(&draftID); err != nil {
		t.Fatal(err)
	}
	mustExec(t, st.Pool, `
		INSERT INTO replay_tests (workspace_id, status, created_at, start_bar_ts, window_end_ts, finished_at, error)
		VALUES ($1, 'failed', $2, $2, $3, $2, 'test')`,
		draftID, now.Add(-24*time.Hour), now.Add(24*time.Hour))
	if err := gw.resumePausedLive(ctx, now); err != nil {
		t.Fatalf("resumePausedLive: %v", err)
	}
	var pausedAt *time.Time
	if err := st.Pool.QueryRow(ctx, `SELECT paused_at FROM workspaces WHERE id = $1`, wsID).Scan(&pausedAt); err != nil {
		t.Fatal(err)
	}
	if pausedAt == nil {
		t.Fatal("failed replay test cleared a safety pause before 60 days")
	}
	mustExec(t, st.Pool, `UPDATE workspaces SET paused_at = $2 WHERE id = $1`, wsID, now.Add(-61*24*time.Hour))
	if err := gw.resumePausedLive(ctx, now); err != nil {
		t.Fatalf("resumePausedLive after 60d: %v", err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT paused_at FROM workspaces WHERE id = $1`, wsID).Scan(&pausedAt); err != nil {
		t.Fatal(err)
	}
	if pausedAt != nil {
		t.Fatalf("workspace still paused after 60 days: %v", pausedAt)
	}
}

func TestGatewayIntegrationRequeueBusyAndArchiveCancelReplay(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()
	t.Run("requeue skips busy workspace without rolling back guardrail update", func(t *testing.T) {
		gw := resetGW(t, st, nil)
		wsID := setupDraftWorkspace(t, st.Pool, "USTEC", "USTECm", "draft")
		mustExec(t, st.Pool, `UPDATE replay_cursors SET active_replay_test_id = 999999 WHERE symbol = 'USTECm' AND timeframe = 'M15'`)
		seedReplayCursor(t, st.Pool, "USTECm", "M15", 999999)
		tx, err := st.Pool.Begin(ctx)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := tx.Exec(ctx, `UPDATE account_guardrails SET profile = 'custom-updated' WHERE account_id = 1`); err != nil {
			_ = tx.Rollback(ctx)
			t.Fatal(err)
		}
		if err := gw.RequeueDraftReplayTestsTx(ctx, tx, time.Now().UTC()); err != nil {
			_ = tx.Rollback(ctx)
			t.Fatalf("RequeueDraftReplayTestsTx returned error on busy cursor: %v", err)
		}
		if err := tx.Commit(ctx); err != nil {
			t.Fatal(err)
		}
		var profile string
		if err := st.Pool.QueryRow(ctx, `SELECT profile FROM account_guardrails WHERE account_id = 1`).Scan(&profile); err != nil {
			t.Fatal(err)
		}
		if profile != "custom-updated" {
			t.Fatalf("guardrail update rolled back: profile=%q", profile)
		}
		_ = wsID
	})
	t.Run("archive cancels running replay tests and clears active cursor", func(t *testing.T) {
		gw := resetGW(t, st, nil)
		wsID := setupDraftWorkspace(t, st.Pool, "XAUUSD", "XAUUSDm", "draft")
		now := time.Now().UTC()
		var testID int64
		if err := st.Pool.QueryRow(ctx, `
			INSERT INTO replay_tests (workspace_id, status, created_at, start_bar_ts, window_end_ts, last_bar_ts)
			VALUES ($1, 'running', $2, $2, $3, $2) RETURNING id`,
			wsID, now.Add(-time.Hour), now.Add(180*24*time.Hour)).Scan(&testID); err != nil {
			t.Fatal(err)
		}
		seedReplayCursor(t, st.Pool, "XAUUSDm", "M15", testID)
		if err := gw.ArchiveWorkspace(ctx, wsID, now); err != nil {
			t.Fatalf("ArchiveWorkspace: %v", err)
		}
		var status, errText string
		if err := st.Pool.QueryRow(ctx, `SELECT status, error FROM replay_tests WHERE id = $1`, testID).Scan(&status, &errText); err != nil {
			t.Fatal(err)
		}
		if status != "cancelled" || errText != "workspace_archived" {
			t.Fatalf("replay test status=%q error=%q, want cancelled/workspace_archived", status, errText)
		}
		var active *int64
		if err := st.Pool.QueryRow(ctx, `SELECT active_replay_test_id FROM replay_cursors WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&active); err != nil {
			t.Fatal(err)
		}
		if active != nil {
			t.Fatalf("active replay cursor not cleared: %d", *active)
		}
	})
}

func TestGatewayIntegrationSeedAccountStartsLiveDisabled(t *testing.T) {
	st := testpg.Open(t)
	gw := resetGW(t, st, nil)
	ctx := context.Background()
	var allowLive bool
	if err := st.Pool.QueryRow(ctx, `SELECT allow_live FROM account_guardrails WHERE account_id = 1`).Scan(&allowLive); err != nil {
		t.Fatal(err)
	}
	if allowLive {
		t.Fatal("fresh SeedAccount must start allow_live=false")
	}
	mustExec(t, st.Pool, `UPDATE account_guardrails SET allow_live = true WHERE account_id = 1`)
	if err := gw.SeedAccount(ctx, 10000, "hedging"); err != nil {
		t.Fatal(err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT allow_live FROM account_guardrails WHERE account_id = 1`).Scan(&allowLive); err != nil {
		t.Fatal(err)
	}
	if !allowLive {
		t.Fatal("SeedAccount must not overwrite an existing allow_live value")
	}
}

func TestGatewayIntegrationTimeoutForwardTestsArchivesStalledDraft(t *testing.T) {
	st := testpg.Open(t)
	gw := resetGW(t, st, nil)
	ctx := context.Background()
	wsID := setupDraftWorkspace(t, st.Pool, "XAUUSD", "XAUUSDm", "draft")
	now := time.Now().UTC()
	var testID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO replay_tests (workspace_id, status, created_at, start_bar_ts, window_end_ts, last_bar_ts)
		VALUES ($1, 'running', $2, $2, $3, $2) RETURNING id`,
		wsID, now.Add(-3*24*time.Hour), now.Add(180*24*time.Hour)).Scan(&testID); err != nil {
		t.Fatal(err)
	}
	seedReplayCursor(t, st.Pool, "XAUUSDm", "M15", testID)
	if err := gw.timeoutForwardTests(ctx, now); err != nil {
		t.Fatalf("timeoutForwardTests: %v", err)
	}
	var testStatus, wsStatus string
	if err := st.Pool.QueryRow(ctx, `SELECT status FROM replay_tests WHERE id = $1`, testID).Scan(&testStatus); err != nil {
		t.Fatal(err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT status FROM workspaces WHERE id = $1`, wsID).Scan(&wsStatus); err != nil {
		t.Fatal(err)
	}
	if testStatus != "timeout" || wsStatus != "archived" {
		t.Fatalf("timeout result test=%q workspace=%q, want timeout/archived", testStatus, wsStatus)
	}
	var active *int64
	if err := st.Pool.QueryRow(ctx, `SELECT active_replay_test_id FROM replay_cursors WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&active); err != nil {
		t.Fatal(err)
	}
	if active != nil {
		t.Fatalf("active replay cursor not cleared: %d", *active)
	}
}

func TestGatewayIntegrationPostFillGuardUsesFreshDBContextAfterSlowClose(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()
	oldTimeout := postFillDBTimeout
	postFillDBTimeout = 200 * time.Millisecond
	defer func() { postFillDBTimeout = oldTimeout }()
	b := &testBroker{
		place: func(context.Context, broker.Order) (broker.Fill, error) {
			mustExec(t, st.Pool, `UPDATE account_guardrails SET allow_live = false WHERE account_id = 1`)
			return broker.Fill{Ticket: "888", Price: 100}, nil
		},
		close: func(context.Context, string) (float64, error) {
			time.Sleep(300 * time.Millisecond)
			return 99, nil
		},
	}
	gw := resetGW(t, st, b)
	wsID := setupLiveWorkspace(t, st.Pool, "XAUUSD", "XAUUSDm")
	res, err := gw.PlaceIntent(ctx, IntentRequest{
		WorkspaceID: wsID, IdemKey: "idem-slow-close", Symbol: "XAUUSDm",
		Side: "buy", Volume: 0.01, RiskPct: 0.5, SL: 90, TP: 110,
		ContractSize: 100, TickSize: 0.01, TickValue: 1,
	})
	if err != nil || res.State != "rejected" || res.Reason != "live trading disabled after fill" {
		t.Fatalf("post-fill slow close result = %+v err=%v", res, err)
	}
	var positions, trades int
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&positions); err != nil {
		t.Fatal(err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM trades WHERE ticket = '888' AND exit_reason = 'post_fill_guard'`).Scan(&trades); err != nil {
		t.Fatal(err)
	}
	if positions != 0 || trades != 1 {
		t.Fatalf("slow close reconciliation positions=%d trades=%d, want 0/1", positions, trades)
	}
}

func TestGatewayIntegrationRequeueReusesClosedWindow(t *testing.T) {
	st := testpg.Open(t)
	gw := resetGW(t, st, nil)
	ctx := context.Background()
	wsID := setupDraftWorkspace(t, st.Pool, "XAUUSD", "XAUUSDm", "draft")
	now := time.Now().UTC().Truncate(time.Microsecond)
	oldStart := now.Add(-200 * 24 * time.Hour)
	oldEnd := oldStart.Add(ReplayWindowDuration)
	var oldID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO replay_tests
			(workspace_id, status, created_at, start_bar_ts, window_end_ts, finished_at)
		VALUES ($1, 'passed', $2, $3, $4, $2) RETURNING id`,
		wsID, oldEnd.Add(time.Hour), oldStart, oldEnd).Scan(&oldID); err != nil {
		t.Fatal(err)
	}
	futureStart := oldEnd
	futureEnd := futureStart.Add(ReplayWindowDuration)
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO replay_tests
			(workspace_id, status, created_at, start_bar_ts, window_end_ts, finished_at)
		VALUES ($1, 'failed', $2, $3, $4, $2)`,
		wsID, now.Add(-time.Hour), futureStart, futureEnd); err != nil {
		t.Fatal(err)
	}
	seedReplayCursor(t, st.Pool, "XAUUSDm", "M15", nil)
	mustExec(t, st.Pool, `UPDATE replay_cursors SET replay_cursor_ts = $1 WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`, now.Add(-58*24*time.Hour))
	mustExec(t, st.Pool, `UPDATE account_guardrails SET max_consec_losses = 0 WHERE account_id = 1`)

	tx, err := st.Pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if err := gw.RequeueDraftReplayTestsTx(ctx, tx, now); err != nil {
		_ = tx.Rollback(ctx)
		t.Fatalf("RequeueDraftReplayTestsTx: %v", err)
	}
	if err := tx.Commit(ctx); err != nil {
		t.Fatal(err)
	}
	var oldStatus string
	if err := st.Pool.QueryRow(ctx, `SELECT status FROM replay_tests WHERE id = $1`, oldID).Scan(&oldStatus); err != nil {
		t.Fatal(err)
	}
	if oldStatus != "cancelled" {
		t.Fatalf("old passed test status=%q, want cancelled", oldStatus)
	}
	var newID int64
	var newStart, newEnd time.Time
	if err := st.Pool.QueryRow(ctx, `
		SELECT id, start_bar_ts, window_end_ts FROM replay_tests
		WHERE workspace_id = $1 AND status = 'running'
		ORDER BY id DESC LIMIT 1`, wsID).Scan(&newID, &newStart, &newEnd); err != nil {
		t.Fatalf("requeued test: %v", err)
	}
	if !newStart.Equal(oldStart) || !newEnd.Equal(oldEnd) {
		t.Fatalf("requeued window = %s..%s, want original %s..%s", newStart, newEnd, oldStart, oldEnd)
	}
	var active *int64
	var cursorTS time.Time
	if err := st.Pool.QueryRow(ctx, `
		SELECT replay_cursor_ts, active_replay_test_id FROM replay_cursors
		WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&cursorTS, &active); err != nil {
		t.Fatal(err)
	}
	if active == nil || *active != newID {
		t.Fatalf("active replay test=%v, want %d", active, newID)
	}
	if !cursorTS.Equal(now.Add(-58 * 24 * time.Hour)) {
		t.Fatalf("requeue advanced replay cursor to %s, want unchanged", cursorTS)
	}
}

func TestPrepareReplayTestRejectsExhaustedRunwayAndStateIncludesAllowLive(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	gw := New(st.Pool, broker.NewFake(100))
	if err := gw.SeedAccount(ctx, 10000, "hedging"); err != nil {
		t.Fatal(err)
	}
	mustExec(t, st.Pool, `UPDATE account_guardrails SET allow_live = true WHERE account_id = 1`)
	state, err := gw.State(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if !state.AllowLive {
		t.Fatal("Gateway.State() did not include allow_live=true")
	}

	now := time.Now().UTC().Truncate(time.Minute)
	seedReplayCursor(t, st.Pool, "XAUUSDm", "M15", nil)
	mustExec(t, st.Pool, `UPDATE replay_cursors SET replay_cursor_ts = $1 WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`, now.Add(-60*24*time.Hour))
	var wsID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('xau-exhausted', 'draft', 'hash-exhausted', 'test', 'XAUUSD') RETURNING id`).Scan(&wsID); err != nil {
		t.Fatal(err)
	}
	tx, err := st.Pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	_, err = prepareReplayTestTx(ctx, tx, wsID, "XAUUSDm", "M15", now)
	_ = tx.Rollback(ctx)
	if !errors.Is(err, ErrReplayRunwayExhausted) {
		t.Fatalf("prepareReplayTestTx with 60d runway = %v, want ErrReplayRunwayExhausted", err)
	}
}

func TestReconcileLateFillRejectsMismatchedSLAndMatchesCentFixture(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	gw := New(st.Pool, broker.NewFake(27900))
	if err := gw.SeedAccount(ctx, 50000, "hedging"); err != nil {
		t.Fatal(err)
	}
	var wsID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('cent-late', 'live', 'hash-cent-late', 'test', 'USTEC') RETURNING id`).Scan(&wsID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO intents (workspace_id, idem_key, state, payload)
		VALUES ($1, 'cent-late-1', 'unknown',
			jsonb_build_object('workspace_id', $1::bigint, 'symbol', 'USTEC.c', 'side', 'sell', 'risk_pct', 1, 'sl', 28037.5, 'tp', 27664.71))`,
		wsID); err != nil {
		t.Fatal(err)
	}

	centSym := func(_ context.Context, _ string) (market.SymbolInfo, error) {
		return market.SymbolInfo{Name: "USTEC.c", ContractSize: 1, TickSize: 0.01, TickValue: 0.001}, nil
	}
	// Mismatched SL must fail closed (not reconcile).
	matched, err := gw.ReconcileLateFill(ctx, market.Position{
		Ticket: 7001, Symbol: "USTEC.c", Type: 1, Volume: 0.10, PriceOpen: 27914.72, SL: 28500.0, TP: 27664.71,
	}, centSym)
	if err != nil || matched {
		t.Fatalf("mismatched SL: matched=%v err=%v, want false/nil", matched, err)
	}
	// Exact cent fixture match succeeds and stores cent tick_value.
	matched, err = gw.ReconcileLateFill(ctx, market.Position{
		Ticket: 7002, Symbol: "USTEC.c", Type: 1, Volume: 0.10, PriceOpen: 27914.72, SL: 28037.5, TP: 27664.71,
	}, centSym)
	if err != nil || !matched {
		t.Fatalf("matching cent fixture: matched=%v err=%v, want true/nil", matched, err)
	}
	var tickVal float64
	if err := st.Pool.QueryRow(ctx, `SELECT tick_value FROM positions WHERE ticket = '7002'`).Scan(&tickVal); err != nil {
		t.Fatal(err)
	}
	if tickVal != 0.001 {
		t.Fatalf("cent position tick_value = %v, want 0.001", tickVal)
	}
}
