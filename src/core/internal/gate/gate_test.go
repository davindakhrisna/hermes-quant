package gate

import "testing"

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
