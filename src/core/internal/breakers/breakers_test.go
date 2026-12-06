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
