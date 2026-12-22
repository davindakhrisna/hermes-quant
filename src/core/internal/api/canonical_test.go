package api

import "testing"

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
