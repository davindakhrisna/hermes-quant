package gateway

import (
	"math"
	"testing"
)

func TestStrategySpecV2ValidationAndHash(t *testing.T) {
	base := func(family string, params map[string]any) WorkspaceConfig {
		return WorkspaceConfig{
			Instrument:      "BTCUSD",
			BrokerSymbol:    "BTCUSDm",
			Timeframe:       "M15",
			SessionStartUTC: "00:00",
			SessionEndUTC:   "00:00",
			TargetWR:        45,
			TargetRR:        1.8,
			DailyDDPct:      5,
			StrategyFamily:  family,
			Params:          params,
		}
	}

	// All 7 families: core five plus technical-basic and weekly-sniper
	for _, fam := range []string{
		"donchian-breakout",
		"mean-reversion",
		"scalp-momentum",
		"dv-zscore-regime",
		"htf-trend-pullback",
		"technical-basic",
		"weekly-sniper",
		"session-vwap",
	} {
		if err := base(fam, nil).Validate(); err != nil {
			t.Fatalf("family %s should validate: %v", fam, err)
		}
	}

	// Unknown family rejected
	if err := base("unknown-magic", nil).Validate(); err == nil {
		t.Fatal("expected unknown strategy family to fail")
	}

	// Daily entry cap validates strictly and rejects malformed values.
	capCases := []struct {
		name  string
		value any
		ok    bool
		want  int
	}{
		{"missing", nil, true, 0},
		{"top-level", 1, true, 1},
		{"nested-entry", map[string]any{"entry": map[string]any{"max_trades_per_day": 2}}, true, 2},
		{"zero", 0, true, 0},
		{"negative", -1, false, 0},
		{"fractional", 1.5, false, 0},
		{"string", "daily", false, 0},
		{"too-large", 21, false, 0},
	}
	for _, tc := range capCases {
		t.Run("max_trades_per_day_"+tc.name, func(t *testing.T) {
			cfg := base("mean-reversion", nil)
			if tc.name == "top-level" {
				cfg.Params = map[string]any{"max_trades_per_day": float64(tc.value.(int))}
			} else if tc.name != "missing" {
				cfg.Params = map[string]any{"max_trades_per_day": tc.value}
				if nested, ok := tc.value.(map[string]any); ok {
					cfg.Params = nested
				}
			}
			err := cfg.Validate()
			if tc.ok && err != nil {
				t.Fatalf("expected valid cap %v, got %v", tc.value, err)
			}
			if !tc.ok && err == nil {
				t.Fatalf("expected invalid cap %v to fail", tc.value)
			}
			if tc.ok {
				got, err := maxTradesPerDayFromParams(cfg.Params)
				if err != nil || got != tc.want {
					t.Fatalf("maxTradesPerDayFromParams() = %d/%v, want %d", got, err, tc.want)
				}
			}
		})
	}

	// Nested StrategySpec v2 validates and produces deterministic hash
	specA := base("dv-zscore-regime", map[string]any{
		"schema_version": 2,
		"entry": map[string]any{
			"er_period":  20.0,
			"z_base":     1.6,
			"min_window": 10.0,
			"max_window": 60.0,
		},
		"regime_filter": map[string]any{
			"vsi_enabled":          true,
			"block_regimes":        []any{"extreme_panic"},
			"gap_breaker_atr":      3.0,
			"panic_decel_required": true,
		},
		"exit": map[string]any{
			"stop_atr":        1.5,
			"reward_ratio":    1.8,
			"be_trigger_r":    1.0,
			"trail_atr":       1.2,
			"exit_on_reverse": false,
			"max_hold_bars":   48.0,
		},
	})
	if err := specA.Validate(); err != nil {
		t.Fatalf("valid StrategySpec v2 failed: %v", err)
	}
	h1, err := specA.Hash()
	if err != nil {
		t.Fatal(err)
	}
	h2, err := specA.Hash()
	if err != nil || h1 != h2 {
		t.Fatalf("hash not deterministic: %s vs %s (%v)", h1, h2, err)
	}

	// Rejects NaN, excessive nesting, empty keys
	if err := base("dv-zscore-regime", map[string]any{"x": math.NaN()}).Validate(); err == nil {
		t.Fatal("expected NaN param to be rejected")
	}
	if err := base("dv-zscore-regime", map[string]any{"": 1.0}).Validate(); err == nil {
		t.Fatal("expected empty param key to be rejected")
	}
	deep := map[string]any{"a": map[string]any{"b": map[string]any{"c": map[string]any{"d": map[string]any{"e": 1.0}}}}}
	if err := base("dv-zscore-regime", deep).Validate(); err == nil {
		t.Fatal("expected overly nested params to be rejected")
	}
}
