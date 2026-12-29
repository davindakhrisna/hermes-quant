package api

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"slices"
	"testing"
	"time"

	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/testpg"
)

func TestChooseWorkspaceSymbol(t *testing.T) {
	cases := []struct {
		name             string
		canonicalSymbol  string
		stored           string
		storedSelectable bool
		want             string
	}{
		{"matching symbol", "XAUUSD", "XAUUSD", false, "XAUUSD"},
		{"selectable cent symbol wins over suffix-less canonical", "USTEC", "USTEC.c", true, "USTEC.c"},
		{"stale broker symbol falls back to canonical", "XAUUSD", "XAUUSDm", false, "XAUUSD"},
		{"unresolved canonical keeps stored symbol", "", "USTEC.c", false, "USTEC.c"},
		{"trimmed comparison", " XAUUSD ", "XAUUSD", false, "XAUUSD"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := chooseWorkspaceSymbol(tc.canonicalSymbol, tc.stored, tc.storedSelectable); got != tc.want {
				t.Fatalf("chooseWorkspaceSymbol() = %q, want %q", got, tc.want)
			}
		})
	}
}

func canonicalBackfillBridge(symbols ...string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/symbols":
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

func TestCanonicalRefreshTriggersBackfill(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")

	srv := httptest.NewServer(canonicalBackfillBridge("XAUUSDm", "USTECm", "BTCUSDm"))
	defer srv.Close()
	h := New(gateway.New(st.Pool, broker.NewFake(100)), st.Pool, market.New(srv.URL), nil)

	req := httptest.NewRequest(http.MethodPost, "/api/canonical-symbols/refresh", bytes.NewBufferString(`{}`))
	req.Header.Set("X-Admin-Token", "secret-human-token")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("refresh status = %d body=%s, want 200", rec.Code, rec.Body.String())
	}

	deadline := time.Now().Add(5 * time.Second)
	for {
		var cursors, bars int
		if err := st.Pool.QueryRow(context.Background(), `SELECT count(*) FROM replay_cursors WHERE timeframe = 'M15'`).Scan(&cursors); err != nil {
			t.Fatal(err)
		}
		if err := st.Pool.QueryRow(context.Background(), `SELECT count(*) FROM bars WHERE timeframe = 'M15'`).Scan(&bars); err != nil {
			t.Fatal(err)
		}
		if cursors == 3 && bars == 360 {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("backfill not triggered: cursors=%d bars=%d, want 3/360", cursors, bars)
		}
		time.Sleep(20 * time.Millisecond)
	}
}

func TestCanonicalManualOverrideTriggersBackfill(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")

	srv := httptest.NewServer(canonicalBackfillBridge("XAUUSDm"))
	defer srv.Close()
	client := market.New(srv.URL)
	h := WithCanonicalBackfill(
		New(gateway.New(st.Pool, broker.NewFake(100)), st.Pool, client, nil),
		st.Pool,
		client,
	)

	req := httptest.NewRequest(http.MethodPost, "/api/canonical-symbols/XAUUSD", bytes.NewBufferString(`{"broker_symbol":"XAUUSDm"}`))
	req.Header.Set("X-Admin-Token", "secret-human-token")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("manual override status = %d body=%s, want 200", rec.Code, rec.Body.String())
	}

	deadline := time.Now().Add(5 * time.Second)
	for {
		var cursors, bars int
		if err := st.Pool.QueryRow(context.Background(), `SELECT count(*) FROM replay_cursors WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&cursors); err != nil {
			t.Fatal(err)
		}
		if err := st.Pool.QueryRow(context.Background(), `SELECT count(*) FROM bars WHERE symbol = 'XAUUSDm' AND timeframe = 'M15'`).Scan(&bars); err != nil {
			t.Fatal(err)
		}
		if cursors == 1 && bars == 120 {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("manual override backfill not triggered: cursors=%d bars=%d, want 1/120", cursors, bars)
		}
		time.Sleep(20 * time.Millisecond)
	}
}
