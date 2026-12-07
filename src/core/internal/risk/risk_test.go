package risk

import (
	"testing"
	"time"
)

func baseState() State {
	start := time.Date(2026, 12, 5, 7, 0, 0, 0, time.UTC)
	return State{
		Equity:        10000,
		DayPnL:        0,
		OpenPositions: 0,
		Now:           start.Add(2 * time.Hour),
		Session:       Session{Start: start, End: start.Add(9 * time.Hour)},
		Limits:        Limits{MaxRiskPct: 0.5, DailyDDPct: 3, MaxPositions: 1},
	}
}

func TestAllowsWithinLimits(t *testing.T) {
	if d := Check(baseState(), Order{RiskPct: 0.25}); !d.Allow {
		t.Fatalf("expected allow, got %q", d.Reason)
	}
}

func TestDeniesOutsideSession(t *testing.T) {
	s := baseState()
	s.Now = s.Session.End.Add(time.Minute)
	if d := Check(s, Order{RiskPct: 0.1}); d.Allow {
		t.Fatal("expected denial outside session")
	}
}

func TestSessionCrossesMidnight(t *testing.T) {
	start := time.Date(2026, 12, 5, 20, 30, 0, 0, time.UTC)
	s := Session{Start: start, End: start.Add(7 * time.Hour)}
	if !s.Contains(start.Add(6 * time.Hour)) {
		t.Fatal("expected window to include 02:30 next day")
	}
	if s.Contains(start.Add(-time.Hour)) {
		t.Fatal("expected window to exclude 19:30")
	}
}

func TestDeniesMaxPositions(t *testing.T) {
	s := baseState()
	s.OpenPositions = 1
	if d := Check(s, Order{RiskPct: 0.1}); d.Allow {
		t.Fatal("expected denial at max positions")
	}
}

func TestDeniesDailyLoss(t *testing.T) {
	s := baseState()
	s.DayPnL = -350 // 3.5% of 10000
	d := Check(s, Order{RiskPct: 0.1})
	if d.Allow {
		t.Fatal("expected denial after daily loss breach")
	}
	if d.Reason == "" {
		t.Fatal("expected a reason")
	}
}

func TestDeniesOversizedRisk(t *testing.T) {
	if d := Check(baseState(), Order{RiskPct: 0.9}); d.Allow {
		t.Fatal("expected denial above MaxRiskPct")
	}
}

func TestDeniesMissingClock(t *testing.T) {
	s := baseState()
	s.Now = time.Time{}
	if d := Check(s, Order{RiskPct: 0.1}); d.Allow {
		t.Fatal("expected denial without a clock")
	}
}

func TestInvalidLimitsFailClosed(t *testing.T) {
	s := baseState()
	s.Limits.MaxRiskPct = 0
	if d := Check(s, Order{RiskPct: 0.1}); d.Allow {
		t.Fatal("expected denial with invalid limits")
	}
}

func TestDeniesMinVolumeOvershoot(t *testing.T) {
	s := baseState()
	// MaxRiskPct = 0.5 -> 15% overshoot ceiling is 0.575%.
	if d := Check(s, Order{RiskPct: 0.25, EffectiveRiskPct: 0.55}); !d.Allow {
		t.Fatalf("expected allow within 15%% tolerance, got %q", d.Reason)
	}
	if d := Check(s, Order{RiskPct: 0.25, EffectiveRiskPct: 1.05}); d.Allow {
		t.Fatal("expected denial when min-volume risk exceeds budget")
	}
}

func TestDeniesConsecutiveLosses(t *testing.T) {
	s := baseState()
	s.Limits.MaxConsecLosses = 3
	s.ConsecLosses = 2
	if d := Check(s, Order{RiskPct: 0.25}); !d.Allow {
		t.Fatalf("expected allow at 2/3 consecutive losses, got %q", d.Reason)
	}
	s.ConsecLosses = 3
	if d := Check(s, Order{RiskPct: 0.25}); d.Allow {
		t.Fatal("expected denial at 3/3 consecutive losses")
	}
}

func TestDeniesNonPositiveEquity(t *testing.T) {
	s := baseState()
	s.Equity = 0
	s.DayPnL = -500
	if d := Check(s, Order{RiskPct: 0.1}); d.Allow {
		t.Fatal("expected fail-closed denial when equity <= 0")
	}
}


func TestDeniesInsufficientFreeMargin(t *testing.T) {
	s := baseState()
	s.MarginFree = 100
	if d := Check(s, Order{RiskPct: 0.25, RequiredMargin: 90}); d.Allow {
		t.Fatal("expected denial when required margin exceeds 85% of free margin")
	}
	if d := Check(s, Order{RiskPct: 0.25, RequiredMargin: 50}); !d.Allow {
		t.Fatalf("expected allow when margin is comfortable, got %q", d.Reason)
	}
}

func TestWeekendWindowDSTWinterAndSummerUTC(t *testing.T) {
	// Zero clock must fail closed on entry.
	zero := WeekendWindow(time.Time{})
	if !zero.BlockEntry || zero.Reason != "state:clock-missing" {
		t.Fatalf("expected zero time to fail closed, got %+v", zero)
	}

	cases := []struct {
		name          string
		utc           time.Time
		blockEntry    bool
		shouldFlatten bool
		forceFlatten  bool
	}{
		// Winter (EST = UTC-5): Fri 2026-12-11 .. Sun 2026-12-13
		{"winter Fri 15:59 EST", time.Date(2026, 12, 11, 20, 59, 0, 0, time.UTC), false, false, false},
		{"winter Fri 16:00 EST cutoff", time.Date(2026, 12, 11, 21, 0, 0, 0, time.UTC), true, false, false},
		{"winter Fri 16:45 EST flatten", time.Date(2026, 12, 11, 21, 45, 0, 0, time.UTC), true, true, false},
		{"winter Fri 16:55 EST force", time.Date(2026, 12, 11, 21, 55, 0, 0, time.UTC), true, true, true},
		{"winter Sat midday", time.Date(2026, 12, 12, 12, 0, 0, 0, time.UTC), true, true, true},
		{"winter Sun 16:59 EST", time.Date(2026, 12, 13, 21, 59, 0, 0, time.UTC), true, true, true},
		{"winter Sun 17:00 EST reopen", time.Date(2026, 12, 13, 22, 0, 0, 0, time.UTC), false, false, false},

		// Summer (EDT = UTC-4): Fri 2026-07-10 .. Sun 2026-07-12
		{"summer Fri 15:59 EDT", time.Date(2026, 7, 10, 19, 59, 0, 0, time.UTC), false, false, false},
		{"summer Fri 16:00 EDT cutoff", time.Date(2026, 7, 10, 20, 0, 0, 0, time.UTC), true, false, false},
		{"summer Fri 16:45 EDT flatten", time.Date(2026, 7, 10, 20, 45, 0, 0, time.UTC), true, true, false},
		{"summer Fri 16:55 EDT force", time.Date(2026, 7, 10, 20, 55, 0, 0, time.UTC), true, true, true},
		{"summer Sat midday", time.Date(2026, 7, 11, 15, 0, 0, 0, time.UTC), true, true, true},
		{"summer Sun 16:59 EDT", time.Date(2026, 7, 12, 20, 59, 0, 0, time.UTC), true, true, true},
		{"summer Sun 17:00 EDT reopen", time.Date(2026, 7, 12, 21, 0, 0, 0, time.UTC), false, false, false},
	}

	for _, tc := range cases {
		got := WeekendWindow(tc.utc)
		if got.BlockEntry != tc.blockEntry || got.ShouldFlatten != tc.shouldFlatten || got.ForceFlatten != tc.forceFlatten {
			t.Errorf("%s (%s): got %+v, want block=%v flatten=%v force=%v",
				tc.name, tc.utc.Format(time.RFC3339), got, tc.blockEntry, tc.shouldFlatten, tc.forceFlatten)
		}
		if tc.blockEntry && got.Reason != "risk:weekend-no-holding" {
			t.Errorf("%s: expected reason risk:weekend-no-holding, got %q", tc.name, got.Reason)
		}
	}
}

func TestCheckNoWeekendHoldingAllowDenyFailClosed(t *testing.T) {
	// Saturday UTC inside a 24/7 BTCUSD session.
	sat := time.Date(2026, 12, 12, 12, 0, 0, 0, time.UTC)
	fullDay := Session{
		Start: time.Date(2026, 12, 12, 0, 0, 0, 0, time.UTC),
		End:   time.Date(2026, 12, 13, 0, 0, 0, 0, time.UTC),
	}

	// Allow when NoWeekendHolding is false (personal 24/7 account).
	sAllow := baseState()
	sAllow.Now = sat
	sAllow.Session = fullDay
	sAllow.Limits.NoWeekendHolding = false
	if d := Check(sAllow, Order{RiskPct: 0.25}); !d.Allow {
		t.Fatalf("expected Saturday allow when NoWeekendHolding=false, got %q", d.Reason)
	}

	// Deny when NoWeekendHolding is true (prop-firm account).
	sDeny := sAllow
	sDeny.Limits.NoWeekendHolding = true
	if d := Check(sDeny, Order{RiskPct: 0.25}); d.Allow || d.Reason != "risk:weekend-no-holding" {
		t.Fatalf("expected risk:weekend-no-holding denial, got %+v", d)
	}

	// Allow after Sunday 17:00 ET reopen (22:05 UTC in winter EST).
	sunReopen := time.Date(2026, 12, 13, 22, 5, 0, 0, time.UTC)
	sReopen := sDeny
	sReopen.Now = sunReopen
	sReopen.Session = Session{
		Start: time.Date(2026, 12, 13, 0, 0, 0, 0, time.UTC),
		End:   time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC),
	}
	if d := Check(sReopen, Order{RiskPct: 0.25}); !d.Allow {
		t.Fatalf("expected allow after Sunday 17:00 ET reopen, got %q", d.Reason)
	}

	// Fail closed when clock is missing.
	sFail := sDeny
	sFail.Now = time.Time{}
	if d := Check(sFail, Order{RiskPct: 0.25}); d.Allow || d.Reason != "state:clock-missing" {
		t.Fatalf("expected fail-closed on missing clock, got %+v", d)
	}
}
