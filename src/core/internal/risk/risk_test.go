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
