package history

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"slices"
	"sync/atomic"
	"testing"
	"time"

	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/testpg"
)

func canonicalTestBridge(healthy *atomic.Bool, symbols ...string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/symbols":
			if healthy != nil && !healthy.Load() {
				w.WriteHeader(http.StatusServiceUnavailable)
				_, _ = w.Write([]byte(`{"error":"bridge offline"}`))
				return
			}
			items := make([]market.SymbolSummary, 0, len(symbols))
			for _, name := range symbols {
				items = append(items, market.SymbolSummary{Name: name, Description: name})
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"symbols": items})
		case "/symbol":
			name := r.URL.Query().Get("name")
			if !slices.Contains(symbols, name) {
				w.WriteHeader(http.StatusNotFound)
				_, _ = w.Write([]byte(`{"error":"not found"}`))
				return
			}
			_ = json.NewEncoder(w).Encode(market.SymbolInfo{
				Name: name, Description: name, ContractSize: 100, TickSize: 0.01,
				TickValue: 1, VolumeMin: 0.01, VolumeMax: 100, VolumeStep: 0.01, Digits: 2,
			})
		case "/bars":
			now := time.Now().UTC().Truncate(15 * time.Minute).Unix()
			bars := make([]market.Bar, 120)
			for i := range bars {
				bars[i] = market.Bar{
					TS:   now - int64(len(bars)-1-i)*86400,
					Open: 1, High: 1, Low: 1, Close: 1, Volume: 1,
				}
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"bars": bars})
		default:
			http.NotFound(w, r)
		}
	}
}

func TestEnsureCanonicalReturnsErrorOnRefreshFailureThenSucceeds(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()

	var healthy atomic.Bool
	srv := httptest.NewServer(canonicalTestBridge(&healthy, "XAUUSDm"))
	defer srv.Close()
	client := market.New(srv.URL)

	if err := EnsureCanonical(ctx, st.Pool, client); err == nil {
		t.Fatal("EnsureCanonical() = nil while bridge refresh fails, want error")
	}
	var barCount, cursorCount int
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM bars WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&barCount); err != nil {
		t.Fatal(err)
	}
	if barCount != 0 {
		t.Fatalf("bars written during failed refresh = %d, want 0", barCount)
	}

	healthy.Store(true)
	if err := EnsureCanonical(ctx, st.Pool, client); err != nil {
		t.Fatalf("EnsureCanonical() after bridge recovers = %v", err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM bars WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&barCount); err != nil {
		t.Fatal(err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM replay_cursors WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&cursorCount); err != nil {
		t.Fatal(err)
	}
	if barCount != 120 || cursorCount != 1 {
		t.Fatalf("barCount=%d cursorCount=%d, want 120/1", barCount, cursorCount)
	}
}

func TestEnsureCanonicalAllowsPartialBrokerCatalog(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()

	srv := httptest.NewServer(canonicalTestBridge(nil, "XAUUSDm"))
	defer srv.Close()

	if err := EnsureCanonical(ctx, st.Pool, market.New(srv.URL)); err != nil {
		t.Fatalf("EnsureCanonical() with one unresolved broker symbol = %v, want nil", err)
	}
	var bars, cursors int
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM bars WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&bars); err != nil {
		t.Fatal(err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM replay_cursors WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&cursors); err != nil {
		t.Fatal(err)
	}
	if bars != 120 || cursors != 1 {
		t.Fatalf("bars=%d cursors=%d, want 120/1", bars, cursors)
	}
}

func TestBackfillResolvedSkipsUnresolvedAndBackfillsResolved(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO canonical_symbols (canonical, broker_symbol)
		VALUES ('XAUUSD', 'XAUUSDm'), ('BTCUSD', NULL)`); err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewServer(canonicalTestBridge(nil, "XAUUSDm"))
	defer srv.Close()

	if err := BackfillResolved(ctx, st.Pool, market.New(srv.URL)); err != nil {
		t.Fatalf("BackfillResolved() = %v", err)
	}
	var bars, cursors int
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM bars`).Scan(&bars); err != nil {
		t.Fatal(err)
	}
	if err := st.Pool.QueryRow(ctx, `SELECT count(*) FROM replay_cursors`).Scan(&cursors); err != nil {
		t.Fatal(err)
	}
	if bars != 120 || cursors != 1 {
		t.Fatalf("bars=%d cursors=%d, want 120/1", bars, cursors)
	}
}
