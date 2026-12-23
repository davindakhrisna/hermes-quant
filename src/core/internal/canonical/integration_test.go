package canonical

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/testpg"
)

func TestRefreshSurfacesUnresolvedSymbolsAndPausesWorkspaces(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, instrument)
		VALUES ('live-ustec', 'live', 'refresh-hash', 'test', 'USTEC')`); err != nil {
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
			_, _ = w.Write([]byte(`{"name":"XAUUSDm","description":"Gold vs US Dollar","contract_size":100,"tick_size":0.01,"tick_value":1,"volume_min":0.01,"volume_max":100,"volume_step":0.01,"digits":2,"swap_long":-12.5,"swap_short":-5}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	err := Refresh(ctx, st.Pool, market.New(srv.URL))
	if err == nil || !strings.Contains(err.Error(), "USTEC") || !strings.Contains(err.Error(), "BTCUSD") {
		t.Fatalf("Refresh error = %v, want surfaced unresolved symbols", err)
	}
	var unresolved *UnresolvedError
	if !errors.As(err, &unresolved) || len(unresolved.Failures) != 2 {
		t.Fatalf("Refresh error type = %T %v, want UnresolvedError with 2 failures", err, err)
	}
	var pausedAt *string
	var pauseReason string
	if err := st.Pool.QueryRow(ctx, `SELECT paused_at::text, pause_reason FROM workspaces WHERE name = 'live-ustec'`).Scan(&pausedAt, &pauseReason); err != nil {
		t.Fatal(err)
	}
	if pausedAt == nil || pauseReason != "canonical symbol unresolved on broker" {
		t.Fatalf("unresolved workspace not paused: pausedAt=%v reason=%q", pausedAt, pauseReason)
	}
}
