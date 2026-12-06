package breakers

import "testing"

func TestNoBreach(t *testing.T) {
	r := Evaluate(State{Equity: 990, DayStart: 1000, WeekStart: 1000, Peak: 1000}, 20)
	if r.Halt || r.Review {
		t.Fatalf("unexpected breach: %+v", r)
	}
}

func TestWeeklyHalt(t *testing.T) {
	r := Evaluate(State{Equity: 900, DayStart: 900, WeekStart: 1000, Peak: 1000}, 20)
	if !r.Halt || r.Source != "account-weekly" {
		t.Fatalf("expected weekly halt: %+v", r)
	}
}

func TestPeakKillWins(t *testing.T) {
	r := Evaluate(State{Equity: 700, DayStart: 700, WeekStart: 700, Peak: 1000}, 20)
	if !r.Halt || r.Source != "account-sync" {
		t.Fatalf("expected kill: %+v", r)
	}
}

func TestReviewBand(t *testing.T) {
	r := Evaluate(State{Equity: 870, DayStart: 1000, WeekStart: 870, Peak: 1000}, 20)
	if r.Halt || !r.Review {
		t.Fatalf("expected review only: %+v", r)
	}
}

func TestEvaluateWithCustomLimits(t *testing.T) {
	// Custom tighter 5% weekly limit triggers even though default 8% would not.
	r := EvaluateWithLimits(
		State{Equity: 940, DayStart: 940, WeekStart: 1000, Peak: 1000},
		Limits{WeeklyPct: 5, ReviewPct: 10, KillPct: 15},
	)
	if !r.Halt || r.Source != "account-weekly" {
		t.Fatalf("expected custom weekly halt: %+v", r)
	}
}

func TestDailyUnrealizedDrawdownHalt(t *testing.T) {
	// Equity dropped 3.5% intraday (unrealized) against 3% daily limit,
	// while weekly and peak DD are still well below their thresholds.
	r := EvaluateWithLimits(
		State{Equity: 965, DayStart: 1000, WeekStart: 1000, Peak: 1000},
		Limits{DailyPct: 3, WeeklyPct: 8, ReviewPct: 12, KillPct: 20},
	)
	if !r.Halt || r.Source != "account-daily" {
		t.Fatalf("expected daily drawdown halt, got %+v", r)
	}
}


func TestPropStaticDrawdownAndProfitTargetAutoLock(t *testing.T) {
	propLimits := Limits{
		DailyPct:        3.2,
		WeeklyPct:       5.0,
		ReviewPct:       5.0,
		KillPct:         6.8,
		DDMode:          "static",
		ProfitTargetPct: 8.0,
	}
	// Equity rose to 5300 then pulled back to 4700: 6.0% below initial 5000 (<6.8% static kill),
	// even though 11.3% below peak 5300 -> static mode must NOT kill yet.
	rSafe := EvaluateWithLimits(
		State{Equity: 4700, InitialEquity: 5000, DayStart: 4750, WeekStart: 4800, Peak: 5300},
		propLimits,
	)
	if rSafe.Halt {
		t.Fatalf("expected no static kill at 6.0%% below initial, got %+v", rSafe)
	}

	// Static breach at 4660 (6.8% below initial 5000) -> kills!
	rKill := EvaluateWithLimits(
		State{Equity: 4660, InitialEquity: 5000, DayStart: 4700, WeekStart: 4700, Peak: 5300},
		propLimits,
	)
	if !rKill.Halt || rKill.Source != "account-sync" || rKill.Reason != "static drawdown kill" {
		t.Fatalf("expected static drawdown kill, got %+v", rKill)
	}

	// Profit target reached (+8.0% = 5400 on 5000 initial) -> auto-locks challenge!
	rTarget := EvaluateWithLimits(
		State{Equity: 5400, InitialEquity: 5000, DayStart: 5300, WeekStart: 5200, Peak: 5400},
		propLimits,
	)
	if !rTarget.Halt || rTarget.Source != "account-target" {
		t.Fatalf("expected profit target auto-halt, got %+v", rTarget)
	}
}


func TestStaticDailyLossAnchoredToInitialEquity(t *testing.T) {
	// FundedNext Stellar Lite ($10k): grew to $10,500 at day start; dropping $330
	// to $10,170 is 3.30% of initial $10,000 (>= 3.2% static daily limit) even
	// though it is only 3.14% of day_start $10,500 -> MUST halt!
	r := EvaluateWithLimits(
		State{Equity: 10170, InitialEquity: 10000, DayStart: 10500, WeekStart: 10000, Peak: 10500},
		Limits{DailyPct: 3.2, WeeklyPct: 5.0, ReviewPct: 5.0, KillPct: 6.8, DDMode: "static"},
	)
	if !r.Halt || r.Source != "account-daily" {
		t.Fatalf("expected static daily halt from initial equity, got %+v", r)
	}
}
