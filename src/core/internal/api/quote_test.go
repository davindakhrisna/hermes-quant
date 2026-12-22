package api

import (
	"testing"
	"time"

	"hermes-quant/core/internal/market"
)

func TestCheckQuoteRejectsStaleOrMalformedQuotes(t *testing.T) {
	now := time.Date(2026, 12, 21, 12, 0, 0, 0, time.UTC)
	maxAge := 5 * time.Minute
	good := market.Tick{Symbol: "USTEC", Bid: 24_000.0, Ask: 24_001.0, Time: now.Add(-time.Minute).Unix()}
	if err := checkQuote(good, now, maxAge); err != nil {
		t.Fatalf("fresh quote rejected: %v", err)
	}
	cases := []struct {
		name string
		tick market.Tick
	}{
		{"missing timestamp", market.Tick{Bid: 1, Ask: 1.1}},
		{"stale", market.Tick{Bid: 1, Ask: 1.1, Time: now.Add(-6 * time.Minute).Unix()}},
		{"future", market.Tick{Bid: 1, Ask: 1.1, Time: now.Add(6 * time.Minute).Unix()}},
		{"non-positive bid", market.Tick{Bid: 0, Ask: 1.1, Time: now.Unix()}},
		{"crossed", market.Tick{Bid: 2, Ask: 1.1, Time: now.Unix()}},
	}
	for _, tc := range cases {
		if err := checkQuote(tc.tick, now, maxAge); err == nil {
			t.Fatalf("%s: expected rejection", tc.name)
		}
	}
}
