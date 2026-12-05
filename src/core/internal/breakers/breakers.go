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

// Evaluate applies the ladder: kill from peak, then weekly halt, then review.
func Evaluate(state State, killPct float64) Result {
	result := Result{
		DayPct:  pctLoss(state.DayStart, state.Equity),
		WeekPct: pctLoss(state.WeekStart, state.Equity),
		PeakPct: pctLoss(state.Peak, state.Equity),
	}
	switch {
	case killPct > 0 && result.PeakPct >= killPct:
		result.Halt = true
		result.Source = "account-sync"
		result.Reason = "peak drawdown kill"
	case result.WeekPct >= WeeklyHaltPct:
		result.Halt = true
		result.Source = "account-weekly"
		result.Reason = "weekly drawdown halt"
	case result.PeakPct >= ReviewPct:
		result.Review = true
	}
	return result
}
