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
	MaxRiskPct         float64
	DailyDDPct         float64
	MaxPositions       int
	MaxTradesPerDay    int
	MaxConsecLosses    int
	NoWeekendHolding   bool
	NoOvernightHolding bool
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
	RiskPct          float64
	EffectiveRiskPct float64
	RequiredMargin   float64
}

// State is the account snapshot the checks run against.
type State struct {
	Equity        float64
	MarginFree    float64
	DayPnL        float64
	OpenPositions int
	TradesToday   int
	ConsecLosses  int
	Now           time.Time
	Session       Session
	Limits        Limits
}

// MaxMinVolumeOvershoot is the maximum allowed ratio of realized risk (after
// clamping to broker volume_min) over MaxRiskPct before the order is denied.
const MaxMinVolumeOvershoot = 1.15

// MaxMarginUtilization caps required margin as a share of broker free margin
// so small accounts and low-leverage prop accounts fail closed before NO_MONEY.
const MaxMarginUtilization = 0.85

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
	if state.Limits.NoWeekendHolding || state.Limits.NoOvernightHolding {
		sw := ScheduleWindow(state.Now, SchedulePolicy{
			NoWeekendHolding:   state.Limits.NoWeekendHolding,
			NoOvernightHolding: state.Limits.NoOvernightHolding,
		})
		if sw.BlockEntry {
			return Deny(sw.Reason)
		}
	}
	if state.OpenPositions >= state.Limits.MaxPositions {
		return Deny("risk:max-positions")
	}
	if state.Limits.MaxTradesPerDay > 0 && state.TradesToday >= state.Limits.MaxTradesPerDay {
		return Deny(fmt.Sprintf("risk:max-trades-per-day %d >= %d", state.TradesToday, state.Limits.MaxTradesPerDay))
	}
	// Daily loss: DayPnL is signed, a loss is negative. Fail closed on
	// non-positive equity rather than skipping the drawdown gate.
	if state.Equity <= 0 {
		return Deny("state:equity-non-positive")
	}
	dayLossPct := -state.DayPnL / state.Equity * 100
	if dayLossPct >= state.Limits.DailyDDPct {
		return Deny(fmt.Sprintf("risk:daily-dd %.2f%% >= %.2f%%", dayLossPct, state.Limits.DailyDDPct))
	}
	if state.Limits.MaxConsecLosses > 0 && state.ConsecLosses >= state.Limits.MaxConsecLosses {
		return Deny(fmt.Sprintf("risk:consec-losses %d >= %d", state.ConsecLosses, state.Limits.MaxConsecLosses))
	}
	if order.RiskPct <= 0 {
		return Deny("risk:risk-pct-missing")
	}
	if order.RiskPct > state.Limits.MaxRiskPct {
		return Deny(fmt.Sprintf("risk:risk-pct %.3f%% > %.3f%%", order.RiskPct, state.Limits.MaxRiskPct))
	}
	if order.EffectiveRiskPct > 0 && order.EffectiveRiskPct > state.Limits.MaxRiskPct*MaxMinVolumeOvershoot {
		return Deny(fmt.Sprintf("risk:min-volume-exceeds-budget %.3f%% > %.3f%%", order.EffectiveRiskPct, state.Limits.MaxRiskPct*MaxMinVolumeOvershoot))
	}
	if order.RequiredMargin > 0 && (state.MarginFree <= 0 || order.RequiredMargin > state.MarginFree*MaxMarginUtilization) {
		return Deny(fmt.Sprintf("risk:insufficient-free-margin %.2f > %.2f", order.RequiredMargin, state.MarginFree*MaxMarginUtilization))
	}
	return Allow()
}
