package canonical

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/jackc/pgx/v5"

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

func TestResolveQuantTekelKSuffixSymbols(t *testing.T) {
	for input, want := range map[string]string{
		"USTEC.k":  "USTEC",
		"XAUUSD.k": "XAUUSD",
		"BTCUSD.k": "BTCUSD",
	} {
		got, ok := CanonicalOf(input)
		if !ok || got != want {
			t.Fatalf("CanonicalOf(%q) = %q/%v, want %q", input, got, ok, want)
		}
	}
	catalog := []market.SymbolSummary{
		{Name: "USTEC.k", Description: "NAS 100 Index"},
		{Name: "XAUUSD.k", Description: "Gold vs US-Dollar"},
		{Name: "BTCUSD.k", Description: "US Dollar #N-BTC/USD #S-SP #T-SPOT"},
	}
	for canonicalName, want := range map[string]string{
		"USTEC":  "USTEC.k",
		"XAUUSD": "XAUUSD.k",
		"BTCUSD": "BTCUSD.k",
	} {
		got, ok := MatchSymbol(canonicalName, catalog)
		if !ok || got != want {
			t.Fatalf("MatchSymbol(%q) = %q/%v, want %q", canonicalName, got, ok, want)
		}
	}
}

func TestManualOverrideValidation(t *testing.T) {
	ctx := context.Background()
	if err := SetManual(ctx, nil, nil, "BAD", "XAUUSD"); err == nil {
		t.Fatal("SetManual accepted unsupported canonical name")
	}
	if err := SetManual(ctx, nil, nil, "XAUUSD", "   "); err == nil {
		t.Fatal("SetManual accepted empty broker symbol")
	}
	if err := SetManual(ctx, nil, nil, "XAUUSD", "XAUUSD"); err == nil {
		t.Fatal("SetManual accepted nil broker client")
	}
	if err := ClearManual(ctx, nil, nil, "BAD"); err == nil {
		t.Fatal("ClearManual accepted unsupported canonical name")
	}
	name, err := normalizeCanonicalName("  xauusd ")
	if err != nil || name != "XAUUSD" {
		t.Fatalf("normalizeCanonicalName = %q/%v, want XAUUSD", name, err)
	}
}

type stubQuerier struct {
	broker *string
	err    error
}

func (s stubQuerier) Query(context.Context, string, ...any) (pgx.Rows, error) {
	return nil, errors.New("unexpected Query")
}

func (s stubQuerier) QueryRow(context.Context, string, ...any) pgx.Row {
	return stubRow{broker: s.broker, err: s.err}
}

type stubRow struct {
	broker *string
	err    error
}

func (r stubRow) Scan(dest ...any) error {
	if r.err != nil {
		return r.err
	}
	target, ok := dest[0].(**string)
	if !ok || len(dest) != 1 {
		return errors.New("unexpected Scan destination")
	}
	*target = r.broker
	return nil
}

func TestWorkspaceBrokerSymbolPrefersResolvedCanonicalMapping(t *testing.T) {
	ctx := context.Background()
	canonicalBroker := "NDX100"
	q := stubQuerier{broker: &canonicalBroker}
	if got := WorkspaceBrokerSymbol(ctx, q, "USTEC", "USTECm"); got != "NDX100" {
		t.Fatalf("WorkspaceBrokerSymbol = %q, want NDX100", got)
	}
	if got := WorkspaceBrokerSymbol(ctx, q, "USTEC", " USTECm "); got != "NDX100" {
		t.Fatalf("WorkspaceBrokerSymbol trimmed fallback = %q, want NDX100", got)
	}
}

func TestWorkspaceBrokerSymbolFallsBackToStoredSymbol(t *testing.T) {
	ctx := context.Background()
	if got := WorkspaceBrokerSymbol(ctx, stubQuerier{err: pgx.ErrNoRows}, "USTEC", " USTEC.c "); got != "USTEC.c" {
		t.Fatalf("WorkspaceBrokerSymbol fallback = %q, want USTEC.c", got)
	}
	if got := WorkspaceBrokerSymbol(ctx, stubQuerier{broker: nil}, "USTEC", "USTEC.c"); got != "USTEC.c" {
		t.Fatalf("WorkspaceBrokerSymbol unresolved = %q, want USTEC.c", got)
	}
	if got := WorkspaceBrokerSymbol(ctx, nil, "XAUUSD", " XAUUSDm "); got != "XAUUSDm" {
		t.Fatalf("WorkspaceBrokerSymbol nil querier = %q, want XAUUSDm", got)
	}
	otherBroker := "EURUSD"
	if got := WorkspaceBrokerSymbol(ctx, stubQuerier{broker: &otherBroker}, "EURUSD", "EURUSDm"); got != "EURUSDm" {
		t.Fatalf("WorkspaceBrokerSymbol non-canonical instrument = %q, want EURUSDm", got)
	}
}

func TestResolveSymbolPrefersSelectableBrokerSymbolOverMapping(t *testing.T) {
	ctx := context.Background()
	canonicalBroker := "NDX100"
	q := stubQuerier{broker: &canonicalBroker}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		name := r.URL.Query().Get("name")
		if name != "USTEC.c" {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"name":"USTEC.c","description":"US Tech 100 cent"}`))
	}))
	defer srv.Close()
	client := market.New(srv.URL)

	got, err := ResolveSymbol(ctx, q, client, "USTEC.c")
	if err != nil || got != "USTEC.c" {
		t.Fatalf("ResolveSymbol(USTEC.c) = %q/%v, want USTEC.c", got, err)
	}
	got, err = ResolveSymbol(ctx, q, client, "USTEC")
	if err != nil || got != "NDX100" {
		t.Fatalf("ResolveSymbol(USTEC) = %q/%v, want NDX100 fallback", got, err)
	}
	if got, err := ResolveSymbol(ctx, q, client, "EURUSD"); err != nil || got != "EURUSD" {
		t.Fatalf("custom symbol = %q/%v, want pass-through", got, err)
	}
	symbol, ok := ResolveWorkspaceSymbol(ctx, q, client, "USTEC", "USTEC.c")
	if !ok || symbol != "USTEC.c" {
		t.Fatalf("ResolveWorkspaceSymbol = %q/%v, want selectable USTEC.c", symbol, ok)
	}
}

func TestResolveSymbolFailsWhenMappingMissingAndSymbolUnselectable(t *testing.T) {
	ctx := context.Background()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.NotFound(w, r)
	}))
	defer srv.Close()
	client := market.New(srv.URL)
	if _, err := ResolveSymbol(ctx, stubQuerier{err: pgx.ErrNoRows}, client, "USTEC.c"); err == nil {
		t.Fatal("expected error when symbol is unselectable and canonical mapping is missing")
	}
}

func TestResolveWorkspaceSymbolPreservesStoredOnTransientProbe(t *testing.T) {
	ctx := context.Background()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
		_, _ = w.Write([]byte(`{"error":"bridge down"}`))
	}))
	defer srv.Close()
	client := market.New(srv.URL)
	canonicalBroker := "NDX100"
	q := stubQuerier{broker: &canonicalBroker}
	symbol, ok := ResolveWorkspaceSymbol(ctx, q, client, "USTEC", "USTEC.c")
	if !ok || symbol != "USTEC.c" {
		t.Fatalf("ResolveWorkspaceSymbol transient probe = %q/%v, want stored USTEC.c fail-closed", symbol, ok)
	}
	if _, err := ResolveSymbol(ctx, q, client, "USTEC"); err == nil {
		t.Fatal("ResolveSymbol must fail closed on transient probe error")
	}
}
