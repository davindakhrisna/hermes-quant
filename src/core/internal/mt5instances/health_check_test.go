package mt5instances

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/testpg"
)

type capturedDryRun struct {
	Host     string
	RPyCPort string
	GUIPort  string
	Mode     string
	Symbol   string
}

func TestHealthCheckPrimaryAndSecondaryRouting(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()

	var mu sync.Mutex
	var calls []capturedDryRun
	bridgeSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/health/dry-run" || r.Method != http.MethodPost {
			http.NotFound(w, r)
			return
		}
		var body struct {
			Mode   string `json:"mode"`
			Symbol string `json:"symbol"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Errorf("decode dry-run body: %v", err)
			http.Error(w, "bad body", http.StatusBadRequest)
			return
		}
		mu.Lock()
		calls = append(calls, capturedDryRun{
			Host:     r.Header.Get("X-MT5-Host"),
			RPyCPort: r.Header.Get("X-MT5-Port"),
			GUIPort:  r.Header.Get("X-MT5-GUI-Port"),
			Mode:     body.Mode,
			Symbol:   body.Symbol,
		})
		mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"ok":         true,
			"mode":       body.Mode,
			"symbol":     body.Symbol,
			"checked_at": "2026-01-02T03:04:05Z",
			"summary":    "All 1 checks passed",
			"error":      "",
			"checks": []map[string]any{
				{
					"name":   "rpyc_connection",
					"ok":     true,
					"status": "pass",
					"detail": "connected",
				},
			},
		})
	}))
	defer bridgeSrv.Close()

	dockerMgr := newFakeDockerMgr()
	svc := NewService(st.Pool, market.New(bridgeSrv.URL), dockerMgr, 4)
	if _, err := svc.Create(ctx, CreateRequest{Slug: "acc2", Name: "Account 2"}); err != nil {
		t.Fatalf("Create acc2: %v", err)
	}
	dockerMgr.mu.Lock()
	secondaryStatus := dockerMgr.created["acc2"]
	secondaryStatus.Health = "healthy"
	dockerMgr.created["acc2"] = secondaryStatus
	dockerMgr.mu.Unlock()
	if _, err := st.Pool.Exec(ctx, `UPDATE mt5_instances SET trading_mode = 'HERETIC' WHERE slug = 'acc2'`); err != nil {
		t.Fatalf("set secondary mode: %v", err)
	}
	if _, err := st.Pool.Exec(ctx, `UPDATE canonical_symbols SET broker_symbol = 'BTCUSDm' WHERE canonical = 'BTCUSD'`); err != nil {
		t.Fatalf("set canonical symbol: %v", err)
	}

	primary, err := svc.HealthCheck(ctx, PrimarySlug, "", "XAUUSD")
	if err != nil {
		t.Fatalf("primary HealthCheck: %v", err)
	}
	if !primary.OK || primary.Slug != PrimarySlug || primary.Name != "Primary MT5" || primary.Mode != "NORMAL" || primary.Symbol != "XAUUSD" {
		t.Fatalf("unexpected primary result: %+v", primary)
	}
	if primary.CheckedAt != "2026-01-02T03:04:05Z" || primary.Error != "" || primary.Summary == "" {
		t.Fatalf("unexpected primary metadata: %+v", primary)
	}
	if len(primary.Checks) != 2 || primary.Checks[0].Name != "container" || !primary.Checks[0].OK || primary.Checks[1].Name != "rpyc_connection" {
		t.Fatalf("unexpected primary checks: %+v", primary.Checks)
	}
	if len(calls) != 1 || calls[0] != (capturedDryRun{Host: "mt5", RPyCPort: "8001", GUIPort: "8091", Mode: "NORMAL", Symbol: "XAUUSD"}) {
		t.Fatalf("unexpected primary bridge call: %+v", calls)
	}

	secondary, err := svc.HealthCheck(ctx, "acc2", "", "")
	if err != nil {
		t.Fatalf("secondary HealthCheck: %v", err)
	}
	if !secondary.OK || secondary.Mode != "HERETIC" || secondary.Symbol != "BTCUSDm" {
		t.Fatalf("unexpected secondary result: %+v", secondary)
	}
	if len(secondary.Checks) != 2 || secondary.Checks[0].Name != "container" || !strings.Contains(secondary.Checks[0].Detail, "healthy") {
		t.Fatalf("unexpected secondary container check: %+v", secondary.Checks)
	}
	if calls[1] != (capturedDryRun{Host: "hermes-quant-mt5-acc2", RPyCPort: "8001", GUIPort: "8091", Mode: "HERETIC", Symbol: "BTCUSDm"}) {
		t.Fatalf("unexpected secondary bridge call: %+v", calls[1])
	}

	override, err := svc.HealthCheck(ctx, "acc2", "NORMAL", "USTEC.c")
	if err != nil {
		t.Fatalf("override HealthCheck: %v", err)
	}
	if override.Mode != "NORMAL" || override.Symbol != "USTEC.c" {
		t.Fatalf("unexpected override result: %+v", override)
	}
	if calls[2].Mode != "NORMAL" || calls[2].Symbol != "USTEC.c" {
		t.Fatalf("unexpected override bridge call: %+v", calls[2])
	}

	dockerMgr.mu.Lock()
	down := dockerMgr.created["acc2"]
	down.Running = false
	down.State = "exited"
	down.StatusText = "Exited (137)"
	dockerMgr.created["acc2"] = down
	dockerMgr.mu.Unlock()
	callCount := len(calls)

	failed, err := svc.HealthCheck(ctx, "acc2", "", "")
	if err != nil {
		t.Fatalf("container-down HealthCheck returned error: %v", err)
	}
	if failed.OK || len(failed.Checks) != 1 || failed.Checks[0].Name != "container" || failed.Checks[0].OK {
		t.Fatalf("expected fail-fast container check, got %+v", failed)
	}
	if !strings.Contains(failed.Checks[0].Detail, "not running") || !strings.Contains(failed.Checks[0].Detail, "Exited (137)") {
		t.Fatalf("container failure detail unclear: %q", failed.Checks[0].Detail)
	}
	if len(calls) != callCount {
		t.Fatalf("bridge was called for a stopped container: calls=%d want=%d", len(calls), callCount)
	}

	if _, err := svc.HealthCheck(ctx, "missing", "", ""); !errors.Is(err, ErrNotFound) {
		t.Fatalf("missing slug error = %v, want ErrNotFound", err)
	}
	if _, err := svc.HealthCheck(ctx, PrimarySlug, "YOLO", ""); err == nil || !strings.Contains(err.Error(), "invalid mode") {
		t.Fatalf("invalid mode error = %v, want invalid mode", err)
	}
}
