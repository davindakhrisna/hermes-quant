// Package breakers evaluates the drawdown ladder from account equity.
package breakers

const (
	WeeklyHaltPct = 8.0
	ReviewPct     = 12.0
)

type State struct {
	Equity        float64
	InitialEquity float64
	DayStart      float64
	WeekStart     float64
	Peak          float64
}

type Result struct {
	DayPct    float64
	WeekPct   float64
	PeakPct   float64
	StaticPct float64
	ProfitPct float64
	Halt      bool
	Source    string
	Reason    string
	Review    bool
}

func pctGain(start, equity float64) float64 {
	if start <= 0 || equity <= start {
		return 0
	}
	return (equity - start) / start * 100
}

func pctLoss(start, equity float64) float64 {
	if start <= 0 || equity >= start {
		return 0
	}
	return (start - equity) / start * 100
}

type Limits struct {
	DailyPct        float64
	WeeklyPct       float64
	ReviewPct       float64
	KillPct         float64
	DDMode          string  // "trailing" (default, from peak) or "static" (from InitialEquity)
	ProfitTargetPct float64 // >0 locks gains and halts once reached (e.g. prop phase 1/2)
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
	dayPct := pctLoss(state.DayStart, state.Equity)
	// Static prop rules (e.g. FundedNext Stellar Lite) measure Daily Loss Limit
	// as a percentage of InitialEquity rather than day_start_equity.
	if limits.DDMode == "static" && state.InitialEquity > 0 && state.Equity < state.DayStart {
		dayPct = (state.DayStart - state.Equity) / state.InitialEquity * 100
	}
	result := Result{
		DayPct:    dayPct,
		WeekPct:   pctLoss(state.WeekStart, state.Equity),
		PeakPct:   pctLoss(state.Peak, state.Equity),
		StaticPct: pctLoss(state.InitialEquity, state.Equity),
		ProfitPct: pctGain(state.InitialEquity, state.Equity),
	}
	maxDDPct := result.PeakPct
	killReason := "peak drawdown kill"
	if limits.DDMode == "static" && state.InitialEquity > 0 {
		maxDDPct = result.StaticPct
		killReason = "static drawdown kill"
	}
	switch {
	case limits.KillPct > 0 && maxDDPct >= limits.KillPct:
		result.Halt = true
		result.Source = "account-sync"
		result.Reason = killReason
	case limits.ProfitTargetPct > 0 && state.InitialEquity > 0 && result.ProfitPct >= limits.ProfitTargetPct:
		result.Halt = true
		result.Source = "account-target"
		result.Reason = "profit target reached"
	case result.WeekPct >= weekly:
		result.Halt = true
		result.Source = "account-weekly"
		result.Reason = "weekly drawdown halt"
	case limits.DailyPct > 0 && result.DayPct >= limits.DailyPct:
		result.Halt = true
		result.Source = "account-daily"
		result.Reason = "daily drawdown halt"
	case maxDDPct >= review:
		result.Review = true
	}
	return result
}
