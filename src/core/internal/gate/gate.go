// Package gate turns a series of R multiples into a promotion verdict.
package gate

const (
	TargetTrades = 200
	MinExpectancy = 0.15
	MinProfitFactor = 1.3
	MaxDrawdownR = 12.0
	MinLast50 = 0.0
)

type Metrics struct {
	N                int     `json:"n"`
	ExpectancyR      float64 `json:"expectancy_r"`
	ProfitFactor     float64 `json:"profit_factor"`
	MaxDrawdownR     float64 `json:"max_drawdown_r"`
	Last50Expectancy float64 `json:"last50_expectancy_r"`
}

type Verdict struct {
	Pass     bool     `json:"pass"`
	Reasons  []string `json:"reasons"`
	Metrics  Metrics  `json:"metrics"`
	Target   int      `json:"target"`
	Progress int      `json:"progress"`
}

func Compute(rs []float64) Metrics {
	m := Metrics{N: len(rs)}
	if m.N == 0 {
		return m
	}
	sum, wins, losses := 0.0, 0.0, 0.0
	for _, r := range rs {
		sum += r
		if r > 0 {
			wins += r
		} else {
			losses += -r
		}
	}
	m.ExpectancyR = sum / float64(m.N)
	if losses > 0 {
		m.ProfitFactor = wins / losses
	} else if wins > 0 {
		// No losing trade yet: keep the value finite so the API can encode it.
		m.ProfitFactor = 999.0
	}
	peak, equity := 0.0, 0.0
	for _, r := range rs {
		equity += r
		if equity > peak {
			peak = equity
		}
		if dd := peak - equity; dd > m.MaxDrawdownR {
			m.MaxDrawdownR = dd
		}
	}
	tail := rs
	if len(tail) > 50 {
		tail = tail[len(tail)-50:]
	}
	tailSum := 0.0
	for _, r := range tail {
		tailSum += r
	}
	m.Last50Expectancy = tailSum / float64(len(tail))
	return m
}

func Evaluate(rs []float64) Verdict {
	m := Compute(rs)
	v := Verdict{Pass: true, Metrics: m, Target: TargetTrades, Progress: m.N, Reasons: []string{}}
	if m.N < TargetTrades {
		v.Pass = false
		v.Reasons = append(v.Reasons, "not enough trades")
	}
	if m.ExpectancyR < MinExpectancy {
		v.Pass = false
		v.Reasons = append(v.Reasons, "expectancy below 0.15R")
	}
	if m.ProfitFactor < MinProfitFactor {
		v.Pass = false
		v.Reasons = append(v.Reasons, "profit factor below 1.3")
	}
	if m.MaxDrawdownR > MaxDrawdownR {
		v.Pass = false
		v.Reasons = append(v.Reasons, "drawdown above 12R")
	}
	if m.Last50Expectancy < MinLast50 {
		v.Pass = false
		v.Reasons = append(v.Reasons, "last 50 trades below zero")
	}
	return v
}
