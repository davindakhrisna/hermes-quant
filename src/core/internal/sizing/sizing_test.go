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

func TestViabilityStandardCentAndPropLowLeverage(t *testing.T) {
	// 1. $15 Standard BTCUSDm (min lot 0.01, $300 stop, 1% max risk, 1:2000 leverage):
	// min-lot risk = $3.00 (20% of $15) -> NOT viable on Standard!
	std := CheckViability(15, 1.0, 300, 0.01, 0.01, 0.01, 43500, 1.0, 2000, 15)
	if std.Viable || std.Status != "insufficient_equity" {
		t.Fatalf("expected insufficient_equity for $15 standard BTCUSDm, got %+v", std)
	}
	if std.MinViableEquity < 250 || std.MinViableEquity > 270 {
		t.Fatalf("unexpected min viable equity for standard BTCUSDm: %.2f", std.MinViableEquity)
	}

	// 2. $15 Cent account = 1,500 USC on BTCUSDc (contract_size=0.01 -> tick_value=0.01 USC per 0.01 tick):
	// 300pt stop * 0.01 lot = 3.00 USC (0.20% of 1,500 USC) -> VIABLE!
	cent := CheckViability(1500, 1.0, 300, 0.01, 0.01, 0.01, 43500, 1.0, 2000, 1500)
	if !cent.Viable || cent.Status != "viable" {
		t.Fatalf("expected viable for $15 (1500 USC) cent account, got %+v", cent)
	}

	// 3. $5,000 Prop Firm account at 1:2 crypto leverage with 0.25 min lot ($43,500 BTC):
	// required margin = 43500 * 1 * 0.25 / 2 = $5,437.50 > $5,000 -> insufficient_margin!
	propLowLev := CheckViability(5000, 0.5, 100, 0.01, 0.01, 0.25, 43500, 1.0, 2, 5000)
	if propLowLev.Viable || propLowLev.Status != "insufficient_margin" {
		t.Fatalf("expected insufficient_margin for low-leverage prop account, got %+v", propLowLev)
	}
}

func TestEffectiveRequiredMarginPrefersBrokerMarginPerLot(t *testing.T) {
	// QuantTekel BTCUSD.k reports account leverage 100, but broker requires 60,292.25 per lot.
	qtMargin := EffectiveRequiredMargin(60292.25, 48234.0, 1.0, 0.05, 100)
	if math.Abs(qtMargin-3014.6125) > 1e-6 {
		t.Fatalf("expected broker margin_per_lot * vol = 3014.6125, got %v", qtMargin)
	}
	// Cent account fallback when margin_per_lot is absent uses contract_size / leverage.
	centMargin := EffectiveRequiredMargin(0, 20000.0, 1.0, 1.0, 500)
	if math.Abs(centMargin-40.0) > 1e-6 {
		t.Fatalf("expected formula fallback 40.0, got %v", centMargin)
	}
}
