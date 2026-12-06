package sizing

import (
	"math"
	"testing"
)

func TestBtcExample(t *testing.T) {
	// 500 equity, 0.25% risk = 1.25; 50 USD stop, 0.01 tick, 0.01 value -> 0.025 lots
	v, err := Volume(500, 0.25, 43000, 42950, 0.01, 0.01, 0.01, 0.01, 100)
	if err != nil {
		t.Fatal(err)
	}
	if math.Abs(v-0.02) > 1e-9 {
		t.Fatalf("volume %v", v)
	}
}

func TestClampsToMinimum(t *testing.T) {
	v, err := Volume(100, 0.25, 100, 90, 0.01, 0.01, 0.01, 0.1, 100)
	if err != nil {
		t.Fatal(err)
	}
	if v != 0.1 {
		t.Fatalf("expected min volume, got %v", v)
	}
}

func TestRejectsMissingStop(t *testing.T) {
	if _, err := Volume(500, 0.25, 100, 0, 0.01, 0.01, 0.01, 0.01, 100); err == nil {
		t.Fatal("expected an error")
	}
}

func TestRejectsZeroTick(t *testing.T) {
	if _, err := Volume(500, 0.25, 100, 90, 0, 0.01, 0.01, 0.01, 100); err == nil {
		t.Fatal("expected an error")
	}
}

func TestStandardCentAndBtcActualRisk(t *testing.T) {
	// Standard USTEC: 10000 USD equity, 0.5% risk = $50, 50 pt stop, tick 0.01 / $0.01 -> 1.0 lot.
	stdVol, err := Volume(10000, 0.5, 20000, 19950, 0.01, 0.01, 0.05, 0.05, 100)
	if err != nil {
		t.Fatal(err)
	}
	stdRisk := ActualRiskPct(10000, stdVol, 20000, 19950, 0.01, 0.01)
	if math.Abs(stdVol-1.0) > 1e-9 || math.Abs(stdRisk-0.5) > 1e-9 {
		t.Fatalf("standard sizing mismatch: vol=%v risk=%v", stdVol, stdRisk)
	}

	// Cent USTEC.c: 1,000,000 USC equity ($10,000), 0.5% = 5,000 USC, tick 0.01 / 0.01 USC -> 100 lots.
	centVol, err := Volume(1000000, 0.5, 20000, 19950, 0.01, 0.01, 0.1, 0.1, 500)
	if err != nil {
		t.Fatal(err)
	}
	centRisk := ActualRiskPct(1000000, centVol, 20000, 19950, 0.01, 0.01)
	if math.Abs(centVol-100.0) > 1e-9 || math.Abs(centRisk-0.5) > 1e-9 {
		t.Fatalf("cent sizing mismatch: vol=%v risk=%v", centVol, centRisk)
	}

	// Small BTCUSDm account: $500 equity, 0.25% = $1.25, wide $500 stop, min lot 0.01 -> $5 actual = 1.0% risk!
	btcVol, err := Volume(500, 0.25, 90000, 89500, 0.01, 0.01, 0.01, 0.01, 100)
	if err != nil {
		t.Fatal(err)
	}
	btcRisk := ActualRiskPct(500, btcVol, 90000, 89500, 0.01, 0.01)
	if math.Abs(btcVol-0.01) > 1e-9 || math.Abs(btcRisk-1.0) > 1e-9 {
		t.Fatalf("btc min-lot actual risk mismatch: vol=%v risk=%v", btcVol, btcRisk)
	}
}
