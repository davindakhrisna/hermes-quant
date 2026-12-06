// Package breakers evaluates the drawdown ladder from account equity.
package breakers

const (
	WeeklyHaltPct = 8.0
	ReviewPct     = 12.0
)

type State struct {
	Equity    float64
	DayStart  float64
	WeekStart float64
	Peak      float64
}

type Result struct {
	DayPct  float64
	WeekPct float64
	PeakPct float64
	Halt    bool
	Source  string
	Reason  string
	Review  bool
}

func pctLoss(start, equity float64) float64 {
	if start <= 0 || equity >= start {
		return 0
	}
	return (start - equity) / start * 100
}

type Limits struct {
	DailyPct  float64
	WeeklyPct float64
	ReviewPct float64
	KillPct   float64
}

// Evaluate applies the ladder with default weekly/review bands.
func Evaluate(state State, killPct float64) Result {
	return EvaluateWithLimits(state, Limits{
		WeeklyPct: WeeklyHaltPct,
		ReviewPct: ReviewPct,
		KillPct:   killPct,
	})
}

// EvaluateWithLimits applies the ladder using database-configured thresholds:
// kill from peak, then weekly halt, then review band.
func EvaluateWithLimits(state State, limits Limits) Result {
	weekly := limits.WeeklyPct
	if weekly <= 0 {
		weekly = WeeklyHaltPct
	}
	review := limits.ReviewPct
	if review <= 0 {
		review = ReviewPct
	}
	result := Result{
		DayPct:  pctLoss(state.DayStart, state.Equity),
		WeekPct: pctLoss(state.WeekStart, state.Equity),
		PeakPct: pctLoss(state.Peak, state.Equity),
	}
	switch {
	case limits.KillPct > 0 && result.PeakPct >= limits.KillPct:
		result.Halt = true
		result.Source = "account-sync"
		result.Reason = "peak drawdown kill"
	case result.WeekPct >= weekly:
		result.Halt = true
		result.Source = "account-weekly"
		result.Reason = "weekly drawdown halt"
	case limits.DailyPct > 0 && result.DayPct >= limits.DailyPct:
		result.Halt = true
		result.Source = "account-daily"
		result.Reason = "daily drawdown halt"
	case result.PeakPct >= review:
		result.Review = true
	}
	return result
}
