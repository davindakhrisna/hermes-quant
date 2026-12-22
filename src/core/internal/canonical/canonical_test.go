package canonical

import (
	"testing"

	"hermes-quant/core/internal/market"
)

func TestResolveCanonicalBrokerAliases(t *testing.T) {
	symbols := []market.SymbolSummary{
		{Name: "XAUUSDm", Description: "Gold vs US Dollar"},
		{Name: "USTECm", Description: "US Tech 100 Index"},
		{Name: "BTCUSDm", Description: "Bitcoin vs US Dollar"},
		{Name: "NDX100", Description: "NAS100"},
		{Name: "EURUSDm", Description: "Euro vs US Dollar"},
	}
	for canonicalName, want := range map[string]string{
		"XAUUSD": "XAUUSDm",
		"USTEC":  "NDX100",
		"BTCUSD": "BTCUSDm",
	} {
		got, ok := resolve(canonicalName, symbols)
		if !ok || got.Name != want {
			t.Fatalf("resolve(%s) = %q/%v, want %q", canonicalName, got.Name, ok, want)
		}
	}
}

func TestResolveDescriptionFallbackAndCentAliases(t *testing.T) {
	symbols := []market.SymbolSummary{
		{Name: "GOLD.c", Description: "Gold spot"},
		{Name: "NAS100.c", Description: "Nasdaq 100 CFD"},
		{Name: "BTCUSD.c", Description: "Bitcoin"},
	}
	for canonicalName, want := range map[string]string{
		"XAUUSD": "GOLD.c",
		"USTEC":  "NAS100.c",
		"BTCUSD": "BTCUSD.c",
	} {
		got, ok := resolve(canonicalName, symbols)
		if !ok || got.Name != want {
			t.Fatalf("resolve(%s) = %q/%v, want %q", canonicalName, got.Name, ok, want)
		}
	}
}

func TestCanonicalOfNormalizesCaseAndPunctuation(t *testing.T) {
	for input, want := range map[string]string{
		"xauusd":  "XAUUSD",
		"XAU/USD": "XAUUSD",
		"USTEC.c": "USTEC",
		"BTCUSDm": "BTCUSD",
		"NAS100":  "USTEC",
		"GOLD":    "XAUUSD",
	} {
		got, ok := CanonicalOf(input)
		if !ok || got != want {
			t.Fatalf("CanonicalOf(%q) = %q/%v, want %q", input, got, ok, want)
		}
	}
}

func TestCanonicalOfNDXAliases(t *testing.T) {
	for input, want := range map[string]string{
		"NDX100":    "USTEC",
		"ndx100":    "USTEC",
		"NDX":       "USTEC",
		"NDX100.c":  "USTEC",
		"NDX100m":   "USTEC",
		"NASDAQ":    "USTEC",
		"TECH100":   "USTEC",
		"USTECH100": "USTEC",
	} {
		got, ok := CanonicalOf(input)
		if !ok || got != want {
			t.Fatalf("CanonicalOf(%q) = %q/%v, want %q", input, got, ok, want)
		}
	}
}

func TestResolveNDX100BrokerSymbol(t *testing.T) {
	symbols := []market.SymbolSummary{{Name: "NDX100", Description: "NAS100"}}
	got, ok := resolve("USTEC", symbols)
	if !ok || got.Name != "NDX100" {
		t.Fatalf("resolve(USTEC) = %q/%v, want NDX100", got.Name, ok)
	}
}
