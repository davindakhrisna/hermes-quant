package risk

import (
	"errors"
	"fmt"
	"time"
)

// Decision is the only outcome of a risk check. There is no implicit allow.
type Decision struct {
	Allow  bool
	Reason string
}

func Allow() Decision { return Decision{Allow: true} }

func Deny(reason string) Decision { return Decision{Allow: false, Reason: reason} }

// Limits are the configured guardrails. Zero values are invalid on purpose:
// a missing limit must be an explicit configuration error, not a silent allow.
type Limits struct {
	MaxRiskPct   float64
	DailyDDPct   float64
	MaxPositions int
}

func (l Limits) Validate() error {
	if l.MaxRiskPct <= 0 {
		return errors.New("risk: MaxRiskPct must be > 0")
	}
	if l.DailyDDPct <= 0 {
		return errors.New("risk: DailyDDPct must be > 0")
	}
	if l.MaxPositions <= 0 {
		return errors.New("risk: MaxPositions must be > 0")
	}
	return nil
}

// Session is a window in UTC. End before start means the window crosses midnight.
type Session struct {
	Start time.Time
	End   time.Time
}

func (s Session) Contains(t time.Time) bool {
	if s.End.Equal(s.Start) {
		return false
	}
	if s.End.After(s.Start) {
		return !t.Before(s.Start) && t.Before(s.End)
	}
	// Crosses midnight: [start, 24h) or [0, end).
	return !t.Before(s.Start) || t.Before(s.End)
}

// Order is the subset of the intent the risk engine needs.
type Order struct {
	RiskPct float64
}

// State is the account snapshot the checks run against.
type State struct {
	Equity       float64
	DayPnL       float64
	OpenPositions int
	Now          time.Time
	Session      Session
	Limits       Limits
}

// Check runs every gate in a fixed order. The first denial wins and the reason
// is machine-readable.
func Check(state State, order Order) Decision {
	if err := state.Limits.Validate(); err != nil {
		return Deny("config:" + err.Error())
	}
	if state.Now.IsZero() {
		return Deny("state:clock-missing")
	}
	if !state.Session.Contains(state.Now) {
		return Deny("session:closed")
	}
	if state.OpenPositions >= state.Limits.MaxPositions {
		return Deny("risk:max-positions")
	}
	// Daily loss: DayPnL is signed, a loss is negative.
	if state.Equity > 0 {
		dayLossPct := -state.DayPnL / state.Equity * 100
		if dayLossPct >= state.Limits.DailyDDPct {
			return Deny(fmt.Sprintf("risk:daily-dd %.2f%% >= %.2f%%", dayLossPct, state.Limits.DailyDDPct))
		}
	}
	if order.RiskPct <= 0 {
		return Deny("risk:risk-pct-missing")
	}
	if order.RiskPct > state.Limits.MaxRiskPct {
		return Deny(fmt.Sprintf("risk:risk-pct %.3f%% > %.3f%%", order.RiskPct, state.Limits.MaxRiskPct))
	}
	return Allow()
}
