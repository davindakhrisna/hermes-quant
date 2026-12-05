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
