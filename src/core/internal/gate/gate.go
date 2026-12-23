// Package gate turns a series of R multiples into a promotion verdict.
package gate

import (
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"time"
)

const (
	TargetTrades    = 200
	MinExpectancy   = 0.15
	MinProfitFactor = 1.3
	MaxDrawdownR    = 12.0
	MinLast50       = 0.0

	// MaxTradingDaysPerReplayWindow is the conservative number of 5-day
	// trading weeks inside the 180-day replay window used to cap the effective
	// sample target when a workspace limits entries per day.
	MaxTradingDaysPerReplayWindow = 120
)

type Metrics struct {
	N                int     `json:"n"`
	ExpectancyR      float64 `json:"expectancy_r"`
	ProfitFactor     float64 `json:"profit_factor"`
	MaxDrawdownR     float64 `json:"max_drawdown_r"`
	Last50Expectancy float64 `json:"last50_expectancy_r"`
	WinRatePct       float64 `json:"win_rate_pct"`
	WeeklyAvgR       float64 `json:"weekly_avg_r"`
	WeeklyWorstR     float64 `json:"weekly_worst_r"`
	TradesPerWeek    float64 `json:"trades_per_week"`
}

type Thresholds struct {
	TargetTrades    int     `json:"target_trades"`
	MinExpectancy   float64 `json:"min_expectancy_r"`
	MinProfitFactor float64 `json:"min_profit_factor"`
	MaxDrawdownR    float64 `json:"max_drawdown_r"`
	MinLast50       float64 `json:"min_last50_r"`
}

func DefaultThresholds() Thresholds {
	return Thresholds{
		TargetTrades:    TargetTrades,
		MinExpectancy:   MinExpectancy,
		MinProfitFactor: MinProfitFactor,
		MaxDrawdownR:    MaxDrawdownR,
		MinLast50:       MinLast50,
	}
}

// ThresholdsFromProfile parses a persisted replay profile snapshot. Missing
// fields fall back to the real gate defaults instead of zero-value thresholds;
// explicit zero fields that are legal in the profile contract are preserved.
func ThresholdsFromProfile(raw []byte) Thresholds {
	t := DefaultThresholds()
	if len(raw) == 0 {
		return t
	}
	var p struct {
		GateTargetTrades   *int     `json:"gate_target_trades"`
		GateMinExpectancyR *float64 `json:"gate_min_expectancy_r"`
		GateMinPF          *float64 `json:"gate_min_profit_factor"`
		GateMaxDDR         *float64 `json:"gate_max_drawdown_r"`
		GateMinLast50R     *float64 `json:"gate_min_last50_r"`
	}
	if err := json.Unmarshal(raw, &p); err != nil {
		return t
	}
	if p.GateTargetTrades != nil && *p.GateTargetTrades > 0 {
		t.TargetTrades = *p.GateTargetTrades
	}
	if p.GateMinExpectancyR != nil {
		t.MinExpectancy = *p.GateMinExpectancyR
	}
	if p.GateMinPF != nil && *p.GateMinPF > 0 {
		t.MinProfitFactor = *p.GateMinPF
	}
	if p.GateMaxDDR != nil && *p.GateMaxDDR > 0 {
		t.MaxDrawdownR = *p.GateMaxDDR
	}
	if p.GateMinLast50R != nil {
		t.MinLast50 = *p.GateMinLast50R
	}
	return t
}

// EffectiveTargetTrades keeps the gate sample requirement attainable when a
// workspace caps entries per trading day inside the 180-day replay window.
func EffectiveTargetTrades(configured, maxTradesPerDay int) int {
	if configured <= 0 || maxTradesPerDay <= 0 {
		return configured
	}
	maxPossible := maxTradesPerDay * MaxTradingDaysPerReplayWindow
	if configured > maxPossible {
		return maxPossible
	}
	return configured
}

type Sample struct {
	R        float64
	ClosedAt int64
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
	winCount := 0
	for _, r := range rs {
		sum += r
		if r > 0 {
			wins += r
			winCount++
		} else {
			losses += -r
		}
	}
	m.ExpectancyR = sum / float64(m.N)
	m.WinRatePct = 100.0 * float64(winCount) / float64(m.N)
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

func sessionStartMinutes(raw string) int {
	text := strings.TrimSpace(raw)
	if text == "" {
		return 0
	}
	var h, m int
	if _, err := fmt.Sscanf(text, "%d:%d", &h, &m); err != nil {
		return 0
	}
	if h < 0 || h >= 24 || m < 0 || m >= 60 {
		return 0
	}
	return h*60 + m
}

func tradingWeekMonday(ts int64, startMinutes int) time.Time {
	shifted := time.Unix(ts, 0).UTC().Add(-time.Duration(startMinutes) * time.Minute)
	d := time.Date(shifted.Year(), shifted.Month(), shifted.Day(), 0, 0, 0, 0, time.UTC)
	weekday := int(d.Weekday())
	if weekday == 0 {
		weekday = 7
	}
	return d.AddDate(0, 0, -(weekday - 1))
}

func ComputeSamples(samples []Sample, sessionStartUTC string) Metrics {
	ordered := make([]Sample, len(samples))
	copy(ordered, samples)
	hasTimestamps := false
	for _, sample := range ordered {
		if sample.ClosedAt > 0 {
			hasTimestamps = true
			break
		}
	}
	if hasTimestamps {
		sort.SliceStable(ordered, func(i, j int) bool {
			return ordered[i].ClosedAt < ordered[j].ClosedAt
		})
	}
	rs := make([]float64, len(ordered))
	for i, sample := range ordered {
		rs[i] = sample.R
	}
	m := Compute(rs)
	if m.N == 0 || !hasTimestamps {
		return m
	}
	startMinutes := sessionStartMinutes(sessionStartUTC)
	weekly := map[int64]float64{}
	var first, last time.Time
	for _, sample := range ordered {
		if sample.ClosedAt <= 0 {
			continue
		}
		monday := tradingWeekMonday(sample.ClosedAt, startMinutes)
		key := monday.Unix()
		weekly[key] += sample.R
		if first.IsZero() || monday.Before(first) {
			first = monday
		}
		if last.IsZero() || monday.After(last) {
			last = monday
		}
	}
	if first.IsZero() {
		return m
	}
	weeks := int(last.Sub(first).Hours()/24/7) + 1
	if weeks < 1 {
		weeks = 1
	}
	total := 0.0
	worst := 0.0
	for i := 0; i < weeks; i++ {
		sum := weekly[first.AddDate(0, 0, 7*i).Unix()]
		total += sum
		if i == 0 || sum < worst {
			worst = sum
		}
	}
	m.WeeklyAvgR = total / float64(weeks)
	m.WeeklyWorstR = worst
	m.TradesPerWeek = float64(m.N) / float64(weeks)
	return m
}

func verdictFromMetrics(m Metrics, t Thresholds) Verdict {
	if t.TargetTrades <= 0 {
		t.TargetTrades = TargetTrades
	}
	if t.MinProfitFactor <= 0 {
		t.MinProfitFactor = MinProfitFactor
	}
	if t.MaxDrawdownR <= 0 {
		t.MaxDrawdownR = MaxDrawdownR
	}
	v := Verdict{Pass: true, Metrics: m, Target: t.TargetTrades, Progress: m.N, Reasons: []string{}}
	if m.N < t.TargetTrades {
		v.Pass = false
		v.Reasons = append(v.Reasons, "not enough trades")
	}
	if m.ExpectancyR < t.MinExpectancy {
		v.Pass = false
		v.Reasons = append(v.Reasons, fmt.Sprintf("expectancy below %.2fR", t.MinExpectancy))
	}
	if m.ProfitFactor < t.MinProfitFactor {
		v.Pass = false
		v.Reasons = append(v.Reasons, fmt.Sprintf("profit factor below %.2f", t.MinProfitFactor))
	}
	if m.MaxDrawdownR > t.MaxDrawdownR {
		v.Pass = false
		v.Reasons = append(v.Reasons, fmt.Sprintf("drawdown above %.2fR", t.MaxDrawdownR))
	}
	if m.Last50Expectancy < t.MinLast50 {
		v.Pass = false
		v.Reasons = append(v.Reasons, "last 50 trades below minimum")
	}
	return v
}

func Evaluate(rs []float64) Verdict {
	return EvaluateWithThresholds(rs, DefaultThresholds())
}

func EvaluateWithThresholds(rs []float64, t Thresholds) Verdict {
	return verdictFromMetrics(Compute(rs), t)
}

func EvaluateSamplesWithThresholds(samples []Sample, t Thresholds, sessionStartUTC string) Verdict {
	return verdictFromMetrics(ComputeSamples(samples, sessionStartUTC), t)
}
