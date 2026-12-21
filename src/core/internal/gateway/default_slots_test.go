package gateway

import (
	"errors"
	"testing"
)

func TestDefaultPaperSlotConfigsCoverCanonicalInstruments(t *testing.T) {
	symbols := map[string]string{
		"BTCUSD": "BTCUSDm",
		"USTEC":  "USTECm",
		"XAUUSD": "XAUUSDm",
	}
	configs, err := buildDefaultPaperSlotConfigs(symbols, 3.2)
	if err != nil {
		t.Fatalf("buildDefaultPaperSlotConfigs: %v", err)
	}
	if len(configs) != 3 {
		t.Fatalf("expected 3 default configs, got %d", len(configs))
	}
	seenInstruments := map[string]bool{}
	seenHashes := map[string]bool{}
	for _, cfg := range configs {
		if err := cfg.Validate(); err != nil {
			t.Fatalf("invalid default config %+v: %v", cfg, err)
		}
		if cfg.BrokerSymbol != symbols[cfg.Instrument] {
			t.Fatalf("%s broker symbol = %q, want %q", cfg.Instrument, cfg.BrokerSymbol, symbols[cfg.Instrument])
		}
		if cfg.Timeframe != "M15" {
			t.Fatalf("%s timeframe = %q, want M15", cfg.Instrument, cfg.Timeframe)
		}
		if cfg.DailyDDPct != 3.2 {
			t.Fatalf("%s daily DD = %v, want 3.2", cfg.Instrument, cfg.DailyDDPct)
		}
		if cfg.StrategyFamily == "" {
			t.Fatalf("%s has an empty strategy family", cfg.Instrument)
		}
		seenInstruments[cfg.Instrument] = true
		hash, err := cfg.Hash()
		if err != nil {
			t.Fatalf("hash %s: %v", cfg.Instrument, err)
		}
		if seenHashes[hash] {
			t.Fatalf("duplicate config hash for %s", cfg.Instrument)
		}
		seenHashes[hash] = true
	}
	for instrument := range symbols {
		if !seenInstruments[instrument] {
			t.Fatalf("missing default config for %s", instrument)
		}
	}
}

func TestDefaultPaperSlotConfigsRequireResolvedSymbols(t *testing.T) {
	_, err := buildDefaultPaperSlotConfigs(map[string]string{
		"BTCUSD": "BTCUSDm",
		"USTEC":  "USTECm",
	}, 3)
	if err == nil {
		t.Fatal("expected unresolved canonical symbol error")
	}
	if !errors.Is(err, ErrDefaultSlotsPending) {
		t.Fatalf("expected ErrDefaultSlotsPending, got %v", err)
	}
	configs, err := buildDefaultPaperSlotConfigs(map[string]string{
		"BTCUSD": "BTCUSDm",
		"USTEC":  "USTECm",
		"XAUUSD": "XAUUSDm",
	}, 0)
	if err != nil {
		t.Fatalf("build defaults with fallback DD: %v", err)
	}
	if configs[0].DailyDDPct != 3 {
		t.Fatalf("fallback daily DD = %v, want 3", configs[0].DailyDDPct)
	}
}
