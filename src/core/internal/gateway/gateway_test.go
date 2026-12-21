package gateway

import (
	"testing"
	"time"
)

func validConfig() WorkspaceConfig {
	return WorkspaceConfig{
		Instrument:      "US100",
		BrokerSymbol:    "USTEC",
		Timeframe:       "M15",
		SessionStartUTC: "07:00",
		SessionEndUTC:   "16:00",
		TargetWR:        55,
		TargetRR:        2,
		StrategyFamily:  "donchian-breakout",
	}
}

func TestValidateRejectsUnknownStrategyFamily(t *testing.T) {
	c := validConfig()
	c.StrategyFamily = "magic"
	if err := c.Validate(); err == nil {
		t.Fatal("expected rejection for an unknown strategy family")
	}
}

func TestEffectiveDailyDD(t *testing.T) {
	cases := []struct {
		ceiling, workspace, want float64
	}{
		{20, 10, 10},
		{20, 0, 20},
		{20, 20, 20},
		{20, 50, 20},
		{0, 10, 10},
		{0, 0, 0},
	}
	for _, c := range cases {
		if got := effectiveDailyDD(c.ceiling, c.workspace); got != c.want {
			t.Errorf("effectiveDailyDD(%v, %v) = %v, want %v", c.ceiling, c.workspace, got, c.want)
		}
	}
}

func TestValidateAcceptsCoherentConfig(t *testing.T) {
	if err := validConfig().Validate(); err != nil {
		t.Fatalf("expected valid config, got %v", err)
	}
}

func TestValidateRejectsThinRR(t *testing.T) {
	c := validConfig()
	c.TargetRR = 0.5
	if err := c.Validate(); err == nil {
		t.Fatal("expected rejection for R < 0.7")
	}
}

func TestValidateRejectsWinRateBelowBreakeven(t *testing.T) {
	c := validConfig()
	c.TargetWR = 30 // break-even at R:2 is 33.3%
	if err := c.Validate(); err == nil {
		t.Fatal("expected rejection below break-even")
	}
}

func TestValidateRejectsExcessiveDailyDD(t *testing.T) {
	c := validConfig()
	c.DailyDDPct = 101
	if err := c.Validate(); err == nil {
		t.Fatal("expected rejection above 100%")
	}
}

func TestValidateRejectsNegativeDailyDD(t *testing.T) {
	c := validConfig()
	c.DailyDDPct = -1
	if err := c.Validate(); err == nil {
		t.Fatal("expected rejection for negative daily DD")
	}
}

func TestValidateAcceptsDailyDD(t *testing.T) {
	c := validConfig()
	c.DailyDDPct = 15
	if err := c.Validate(); err != nil {
		t.Fatalf("expected daily DD 15 to be valid, got %v", err)
	}
}

func TestValidateRejectsUnknownTimeframe(t *testing.T) {
	c := validConfig()
	c.Timeframe = "M3"
	if err := c.Validate(); err == nil {
		t.Fatal("expected rejection for unknown timeframe")
	}
}

func TestValidateRejectsBadClock(t *testing.T) {
	c := validConfig()
	c.SessionStartUTC = "7am"
	if err := c.Validate(); err == nil {
		t.Fatal("expected rejection for malformed clock")
	}
}

func TestHashIsStableAndConfigSensitive(t *testing.T) {
	a, err := validConfig().Hash()
	if err != nil {
		t.Fatal(err)
	}
	b, err := validConfig().Hash()
	if err != nil {
		t.Fatal(err)
	}
	if a != b {
		t.Fatalf("hash must be stable: %s != %s", a, b)
	}
	c := validConfig()
	c.BrokerSymbol = "USTEC.c"
	d, err := c.Hash()
	if err != nil {
		t.Fatal(err)
	}
	if a == d {
		t.Fatal("changing the broker symbol must change the hash")
	}
}

func TestBuildSessionWrapsMidnight(t *testing.T) {
	c := validConfig()
	c.SessionStartUTC = "20:30"
	c.SessionEndUTC = "03:30"
	now := time.Date(2026, 12, 5, 22, 0, 0, 0, time.UTC)
	s, err := buildSession(c, now)
	if err != nil {
		t.Fatal(err)
	}
	if s.End.Sub(s.Start) != 7*time.Hour {
		t.Fatalf("expected a 7h window, got %v", s.End.Sub(s.Start))
	}
	if !s.Contains(now) {
		t.Fatal("expected the window to contain 22:00 UTC")
	}
	if s.Contains(now.Add(6 * time.Hour)) {
		t.Fatal("expected 04:00 UTC outside the window")
	}
}

func TestSamePayloadNormalisesKeyOrder(t *testing.T) {
	if !samePayload([]byte(`{"a":1,"b":2}`), []byte(`{"b":2,"a":1}`)) {
		t.Fatal("key order must not change identity")
	}
	if samePayload([]byte(`{"a":1}`), []byte(`{"a":2}`)) {
		t.Fatal("different payloads must not match")
	}
}
func TestSameCanonicalInstrument(t *testing.T) {
	if !sameCanonicalInstrument("XAUUSDm", "XAUUSD") {
		t.Fatal("expected broker suffix alias to match canonical XAUUSD")
	}
	if !sameCanonicalInstrument("XAUUSD", "XAUUSDm") {
		t.Fatal("expected canonical and suffix alias to match")
	}
	if sameCanonicalInstrument("XAUUSDm", "BTCUSDm") {
		t.Fatal("different instruments must not match")
	}
	if sameCanonicalInstrument("XAUUSDm", "BOGUS") {
		t.Fatal("unknown symbol must not match")
	}
}
