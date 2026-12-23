package gate

import (
	"testing"
	"time"
)

func TestEmptyIsNotAPass(t *testing.T) {
	v := Evaluate(nil)
	if v.Pass || v.Progress != 0 {
		t.Fatalf("empty sample must not pass: %+v", v)
	}
}

func TestStrongSamplePasses(t *testing.T) {
	rs := make([]float64, 200)
	for i := range rs {
		if i%3 == 0 {
			rs[i] = -1
		} else {
			rs[i] = 1.5
		}
	}
	v := Evaluate(rs)
	if !v.Pass {
		t.Fatalf("expected pass, got %+v", v)
	}
}

func TestDrawdownRejects(t *testing.T) {
	rs := make([]float64, 200)
	for i := range rs {
		rs[i] = 0.5
	}
	for i := 0; i < 30; i++ {
		rs[i] = -1
	}
	v := Evaluate(rs)
	if v.Pass || v.Metrics.MaxDrawdownR < 12 {
		t.Fatalf("expected drawdown rejection: %+v", v)
	}
}

func TestProfileThresholdsOverrideDefaults(t *testing.T) {
	rs := make([]float64, 120)
	for i := range rs {
		rs[i] = 0.2
	}
	th := DefaultThresholds()
	th.TargetTrades = 100
	th.MinExpectancy = 0.1
	if v := EvaluateWithThresholds(rs, th); !v.Pass || v.Target != 100 {
		t.Fatalf("profile thresholds should pass 120 trades: %+v", v)
	}
	th.TargetTrades = 200
	if v := EvaluateWithThresholds(rs, th); v.Pass {
		t.Fatalf("target above sample must fail: %+v", v)
	}
}

func TestProfitFactorAndTail(t *testing.T) {
	rs := make([]float64, 200)
	for i := 0; i < 150; i++ {
		rs[i] = 1
	}
	for i := 150; i < 200; i++ {
		rs[i] = -0.01
	}
	v := Evaluate(rs)
	if v.Pass {
		t.Fatalf("losing tail must block promotion: %+v", v)
	}
	if v.Metrics.Last50Expectancy >= 0 {
		t.Fatalf("tail expectancy should be negative: %+v", v.Metrics)
	}
}

func TestEffectiveTargetTradesWithDailyCap(t *testing.T) {
	if got := EffectiveTargetTrades(200, 0); got != 200 {
		t.Fatalf("unlimited cap changed target: %d", got)
	}
	if got := EffectiveTargetTrades(200, 1); got != 120 {
		t.Fatalf("cap=1 target = %d, want 120", got)
	}
	if got := EffectiveTargetTrades(90, 1); got != 90 {
		t.Fatalf("lower configured target changed: %d", got)
	}
	if got := EffectiveTargetTrades(200, 2); got != 200 {
		t.Fatalf("cap=2 target = %d, want 200", got)
	}
}

func TestWeeklyMetricsFromSamples(t *testing.T) {
	// Session starts at 00:00. Weeks: Mon 2026-01-05 and Mon 2026-01-12.
	mon := time.Date(2026, 1, 5, 0, 0, 0, 0, time.UTC)
	nextMon := mon.AddDate(0, 0, 7)
	samples := []Sample{
		{R: 2.0, ClosedAt: mon.Add(12 * time.Hour).Unix()},
		{R: 1.0, ClosedAt: mon.Add(24 * time.Hour).Unix()},
		{R: -1.0, ClosedAt: nextMon.Add(6 * time.Hour).Unix()},
		{R: 2.0, ClosedAt: nextMon.Add(12 * time.Hour).Unix()},
	}
	m := ComputeSamples(samples, "00:00")
	if m.N != 4 || m.WinRatePct != 75.0 {
		t.Fatalf("unexpected sample metrics: %+v", m)
	}
	if m.WeeklyAvgR != 2.0 || m.WeeklyWorstR != 1.0 || m.TradesPerWeek != 2.0 {
		t.Fatalf("unexpected weekly metrics: %+v", m)
	}
	// With a 07:00 session boundary, Monday 06:00 belongs to the prior trading
	// week while Monday 08:00 starts the new trading week.
	boundary := []Sample{
		{R: 1.0, ClosedAt: mon.Add(6 * time.Hour).Unix()},
		{R: 1.0, ClosedAt: mon.Add(8 * time.Hour).Unix()},
	}
	m2 := ComputeSamples(boundary, "07:00")
	if m2.WeeklyAvgR != 1.0 || m2.TradesPerWeek != 1.0 {
		t.Fatalf("session start boundary not reflected in weekly metrics: %+v", m2)
	}
	m3 := ComputeSamples(boundary, "00:00")
	if m3.WeeklyAvgR != 2.0 || m3.TradesPerWeek != 2.0 {
		t.Fatalf("midnight boundary grouped same week unexpectedly: %+v", m3)
	}
	// An empty middle week is included in the denominator and worst-week metric.
	emptyGap := []Sample{
		{R: 2.0, ClosedAt: mon.Add(12 * time.Hour).Unix()},
		{R: 1.0, ClosedAt: mon.AddDate(0, 0, 14).Add(12 * time.Hour).Unix()},
	}
	m4 := ComputeSamples(emptyGap, "00:00")
	if m4.WeeklyAvgR != 1.0 || m4.WeeklyWorstR != 0.0 || m4.TradesPerWeek != 2.0/3.0 {
		t.Fatalf("empty week not accounted correctly: %+v", m4)
	}
}

func TestThresholdsFromProfileFallsBackToDefaultsForMissingFields(t *testing.T) {
	def := DefaultThresholds()
	if got := ThresholdsFromProfile(nil); got != def {
		t.Fatalf("nil profile = %+v, want defaults %+v", got, def)
	}
	if got := ThresholdsFromProfile([]byte(`{}`)); got != def {
		t.Fatalf("empty profile = %+v, want defaults %+v", got, def)
	}
	if got := ThresholdsFromProfile([]byte(`{"gate_target_trades":100}`)); got.TargetTrades != 100 || got.MinExpectancy != def.MinExpectancy || got.MinProfitFactor != def.MinProfitFactor || got.MaxDrawdownR != def.MaxDrawdownR {
		t.Fatalf("partial profile did not keep defaults: %+v", got)
	}
	got := ThresholdsFromProfile([]byte(`{"gate_target_trades":50,"gate_min_expectancy_r":0,"gate_min_profit_factor":1.0,"gate_max_drawdown_r":5,"gate_min_last50_r":-0.2}`))
	if got.TargetTrades != 50 || got.MinExpectancy != 0 || got.MinProfitFactor != 1.0 || got.MaxDrawdownR != 5 || got.MinLast50 != -0.2 {
		t.Fatalf("explicit fields not preserved: %+v", got)
	}
}

func TestComputeSamplesSortsChronologically(t *testing.T) {
	base := time.Date(2026, 1, 5, 12, 0, 0, 0, time.UTC).Unix()
	unsorted := []Sample{
		{R: 1, ClosedAt: base + 300},
		{R: -1, ClosedAt: base + 100},
		{R: 2, ClosedAt: base + 200},
	}
	sorted := []Sample{
		{R: -1, ClosedAt: base + 100},
		{R: 2, ClosedAt: base + 200},
		{R: 1, ClosedAt: base + 300},
	}
	a := ComputeSamples(unsorted, "00:00")
	b := ComputeSamples(sorted, "00:00")
	if a != b {
		t.Fatalf("chronological sorting mismatch: unsorted=%+v sorted=%+v", a, b)
	}
	if a.MaxDrawdownR != 1 {
		t.Fatalf("chronological drawdown should be 1R after -1 then +2/+1, got %+v", a)
	}
}
