package recorder

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"

	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/testpg"
)

func TestSyncRecordsLiveWorkspaceWithoutPaperTrack(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()

	var mu sync.Mutex
	requests := make(map[string]bool)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.URL.Path != "/bars" {
			http.NotFound(w, r)
			return
		}
		symbol := r.URL.Query().Get("symbol")
		timeframe := r.URL.Query().Get("timeframe")
		mu.Lock()
		requests[r.Method+" "+r.URL.Path+" "+symbol+"/"+timeframe] = true
		mu.Unlock()
		_ = json.NewEncoder(w).Encode(map[string]any{"bars": []market.Bar{{
			TS: 1700000000, Open: 1, High: 2, Low: 0.5, Close: 1.5, Volume: 10,
		}}})
	}))
	defer srv.Close()

	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO canonical_symbols (canonical, broker_symbol)
		VALUES ('XAUUSD', 'XAUUSDm'), ('USTEC', 'USTECm')`); err != nil {
		t.Fatal(err)
	}
	var liveID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('live-xau', 'live', 'recorder-live-hash', 'test', 'XAUUSD')
		RETURNING id`).Scan(&liveID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO workspace_configs (workspace_id, instrument, broker_symbol, timeframe,
			session_start_utc, session_end_utc, target_wr, target_rr, daily_dd_pct, strategy_family, params)
		VALUES ($1, 'XAUUSD', 'XAUUSDm', 'M15', '00:00', '00:00', 55, 2, 10, 'donchian-breakout', '{}'::jsonb)`,
		liveID); err != nil {
		t.Fatal(err)
	}
	var draftID int64
	if err := st.Pool.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('draft-ustec', 'draft', 'recorder-draft-hash', 'test', 'USTEC')
		RETURNING id`).Scan(&draftID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO workspace_configs (workspace_id, instrument, broker_symbol, timeframe,
			session_start_utc, session_end_utc, target_wr, target_rr, daily_dd_pct, strategy_family, params)
		VALUES ($1, 'USTEC', 'USTECm', 'M15', '00:00', '00:00', 55, 2, 10, 'donchian-breakout', '{}'::jsonb)`,
		draftID); err != nil {
		t.Fatal(err)
	}
	var tracks int
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM paper_tracks`).Scan(&tracks); err != nil {
		t.Fatal(err)
	}
	if tracks != 0 {
		t.Fatalf("paper_tracks seeded = %d, want 0", tracks)
	}

	r := New(st.Pool, market.New(srv.URL))
	if err := r.sync(ctx); err != nil {
		t.Fatalf("sync() = %v", err)
	}

	mu.Lock()
	defer mu.Unlock()
	if !requests["GET /bars XAUUSDm/M15"] {
		t.Fatalf("live workspace without paper_tracks was not recorded; requests=%v", requests)
	}
	for key := range requests {
		if key == "GET /bars USTECm/M15" || key == "GET /bars USTECm/M5" || key == "GET /bars USTECm/H1" {
			t.Fatalf("draft workspace without running paper_track was recorded: %s", key)
		}
	}
	var stored int
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM bars WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&stored); err != nil {
		t.Fatal(err)
	}
	if stored == 0 {
		t.Fatal("expected live workspace M15 bars persisted")
	}
}
