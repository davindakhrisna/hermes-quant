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

func TestDailyTradeCapAllowsBelowAndDeniesAtCap(t *testing.T) {
	s := baseState()
	s.Limits.MaxTradesPerDay = 1
	s.TradesToday = 0
	if d := Check(s, Order{RiskPct: 0.1}); !d.Allow {
		t.Fatalf("expected allow below daily cap, got %q", d.Reason)
	}
	s.TradesToday = 1
	if d := Check(s, Order{RiskPct: 0.1}); d.Allow || d.Reason != "risk:max-trades-per-day 1 >= 1" {
		t.Fatalf("expected daily cap denial, got %+v", d)
	}
	s.Limits.MaxTradesPerDay = 0
	if d := Check(s, Order{RiskPct: 0.1}); !d.Allow {
		t.Fatalf("zero cap must mean unlimited: %q", d.Reason)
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
	s.MarginFree = 0
	if d := Check(s, Order{RiskPct: 0.25, RequiredMargin: 50}); d.Allow {
		t.Fatal("expected fail-closed denial when required margin has no reported free margin")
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

func TestDailyCloseWindowDSTTransitionsUTC(t *testing.T) {
	// Zero clock must fail closed on entry.
	zero := DailyCloseWindow(time.Time{})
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
		// Winter weekday (EST = UTC-5): Tue 2026-12-08
		{"winter Tue 15:59 EST", time.Date(2026, 12, 8, 20, 59, 59, 0, time.UTC), false, false, false},
		{"winter Tue 16:00 EST cutoff", time.Date(2026, 12, 8, 21, 0, 0, 0, time.UTC), true, false, false},
		{"winter Tue 16:44:59 EST pre-flatten", time.Date(2026, 12, 8, 21, 44, 59, 0, time.UTC), true, false, false},
		{"winter Tue 16:45:00 EST flatten (15m pre-close)", time.Date(2026, 12, 8, 21, 45, 0, 0, time.UTC), true, true, false},
		{"winter Tue 16:55:00 EST force flatten", time.Date(2026, 12, 8, 21, 55, 0, 0, time.UTC), true, true, true},
		{"winter Tue 17:00:00 EST close/rollover", time.Date(2026, 12, 8, 22, 0, 0, 0, time.UTC), true, true, true},
		{"winter Tue 17:59:59 EST rollover end", time.Date(2026, 12, 8, 22, 59, 59, 0, time.UTC), true, true, true},
		{"winter Tue 18:00:00 EST reopen", time.Date(2026, 12, 8, 23, 0, 0, 0, time.UTC), false, false, false},

		// Summer weekday (EDT = UTC-4): Tue 2026-07-07
		{"summer Tue 15:59 EDT", time.Date(2026, 7, 7, 19, 59, 59, 0, time.UTC), false, false, false},
		{"summer Tue 16:00 EDT cutoff", time.Date(2026, 7, 7, 20, 0, 0, 0, time.UTC), true, false, false},
		{"summer Tue 16:45 EDT flatten (15m pre-close)", time.Date(2026, 7, 7, 20, 45, 0, 0, time.UTC), true, true, false},
		{"summer Tue 16:55 EDT force flatten", time.Date(2026, 7, 7, 20, 55, 0, 0, time.UTC), true, true, true},
		{"summer Tue 17:00 EDT close/rollover", time.Date(2026, 7, 7, 21, 0, 0, 0, time.UTC), true, true, true},
		{"summer Tue 17:59:59 EDT rollover end", time.Date(2026, 7, 7, 21, 59, 59, 0, time.UTC), true, true, true},
		{"summer Tue 18:00 EDT reopen", time.Date(2026, 7, 7, 22, 0, 0, 0, time.UTC), false, false, false},

		// DST Spring-Forward transition (Sun 2026-03-08 -> EDT UTC-4)
		{"post spring-forward Mon 16:45 EDT", time.Date(2026, 3, 9, 20, 45, 0, 0, time.UTC), true, true, false},
		{"post spring-forward Mon 18:00 EDT", time.Date(2026, 3, 9, 22, 0, 0, 0, time.UTC), false, false, false},

		// DST Fall-Back transition (Sun 2026-11-01 -> EST UTC-5)
		{"post fall-back Mon 15:45 EST (20:45 UTC not yet)", time.Date(2026, 11, 2, 20, 45, 0, 0, time.UTC), false, false, false},
		{"post fall-back Mon 16:45 EST (21:45 UTC flatten)", time.Date(2026, 11, 2, 21, 45, 0, 0, time.UTC), true, true, false},
		{"post fall-back Mon 18:00 EST reopen", time.Date(2026, 11, 2, 23, 0, 0, 0, time.UTC), false, false, false},
	}

	for _, tc := range cases {
		got := DailyCloseWindow(tc.utc)
		if got.BlockEntry != tc.blockEntry || got.ShouldFlatten != tc.shouldFlatten || got.ForceFlatten != tc.forceFlatten {
			t.Errorf("%s (%s): got %+v, want block=%v flatten=%v force=%v",
				tc.name, tc.utc.Format(time.RFC3339), got, tc.blockEntry, tc.shouldFlatten, tc.forceFlatten)
		}
		if tc.blockEntry && got.Reason != "risk:daily-preclose-cutoff" {
			t.Errorf("%s: expected reason risk:daily-preclose-cutoff, got %q", tc.name, got.Reason)
		}
		if tc.shouldFlatten && got.FlattenReason != "daily-preclose-flatten" {
			t.Errorf("%s: expected flatten reason daily-preclose-flatten, got %q", tc.name, got.FlattenReason)
		}
	}
}

func TestCombinedSchedulePolicyAndCheckDailyFlatten(t *testing.T) {
	both := SchedulePolicy{NoWeekendHolding: true, NoOvernightHolding: true}

	// Sunday 17:00 EST (22:00 UTC winter): weekend ended at 17:00 ET,
	// daily window seamlessly holds until 18:00 ET CME/USTEC/XAUUSD reopen.
	sun1700 := time.Date(2026, 12, 13, 22, 0, 0, 0, time.UTC)
	got17 := ScheduleWindow(sun1700, both)
	if !got17.BlockEntry || !got17.ShouldFlatten || !got17.ForceFlatten {
		t.Fatalf("expected combined policy to stay blocked/flattening at Sun 17:00 ET, got %+v", got17)
	}
	sun1800 := time.Date(2026, 12, 13, 23, 0, 0, 0, time.UTC)
	got18 := ScheduleWindow(sun1800, both)
	if got18.BlockEntry || got18.ShouldFlatten {
		t.Fatalf("expected combined policy to reopen at Sun 18:00 ET, got %+v", got18)
	}

	// Risk Check: Tuesday 16:10 EDT (20:10 UTC) inside 24/7 BTCUSD session.
	tue := time.Date(2026, 7, 7, 20, 10, 0, 0, time.UTC)
	s := baseState()
	s.Now = tue
	s.Session = Session{
		Start: time.Date(2026, 7, 7, 0, 0, 0, 0, time.UTC),
		End:   time.Date(2026, 7, 8, 0, 0, 0, 0, time.UTC),
	}
	s.Limits.NoOvernightHolding = false
	if d := Check(s, Order{RiskPct: 0.25}); !d.Allow {
		t.Fatalf("expected allow when NoOvernightHolding=false, got %q", d.Reason)
	}
	s.Limits.NoOvernightHolding = true
	if d := Check(s, Order{RiskPct: 0.25}); d.Allow || d.Reason != "risk:daily-preclose-cutoff" {
		t.Fatalf("expected risk:daily-preclose-cutoff denial, got %+v", d)
	}
	s.Now = time.Time{}
	if d := Check(s, Order{RiskPct: 0.25}); d.Allow || d.Reason != "state:clock-missing" {
		t.Fatalf("expected fail-closed on missing clock, got %+v", d)
	}
}
