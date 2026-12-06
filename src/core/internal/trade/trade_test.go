package trade

import (
	"math"
	"testing"
)

func TestLongWin(t *testing.T) {
	pnl, r := Compute("buy", 100, 110, 95, 1, 0.01, 0.01)
	if math.Abs(pnl-10) > 1e-9 {
		t.Fatalf("pnl %v", pnl)
	}
	if math.Abs(r-2) > 1e-9 {
		t.Fatalf("r %v", r)
	}
}

func TestShortWin(t *testing.T) {
	pnl, r := Compute("sell", 100, 90, 105, 2, 0.01, 0.01)
	if math.Abs(pnl-20) > 1e-9 {
		t.Fatalf("pnl %v", pnl)
	}
	if math.Abs(r-2) > 1e-9 {
		t.Fatalf("r %v", r)
	}
}

func TestMissingStopHasNoR(t *testing.T) {
	if _, r := Compute("buy", 100, 110, 0, 1, 0.01, 0.01); r != 0 {
		t.Fatalf("expected zero R without a stop, got %v", r)
	}
}

func TestMissingSymbolInfo(t *testing.T) {
	pnl, r := Compute("buy", 100, 110, 95, 1, 0, 0)
	if pnl != 0 || r != 0 {
		t.Fatalf("expected zeros, got %v %v", pnl, r)
	}
}

func TestComputeNetIncludesCommissionAndSwap(t *testing.T) {
	// Standard account: gross +10, commission -0.50, swap -0.50 -> net +9.0, risk 5.0 -> 1.8R
	pnl, r := ComputeNet("buy", 100, 110, 95, 1, 0.01, 0.01, 10.0, -0.5, -0.5, true)
	if math.Abs(pnl-9.0) > 1e-9 || math.Abs(r-1.8) > 1e-9 {
		t.Fatalf("standard net mismatch: pnl=%v r=%v", pnl, r)
	}
	// Cent account fixture (scaled x100): gross +1000 USC, comm -50, swap -50 -> net +900, risk 500 -> 1.8R
	cPnl, cR := ComputeNet("buy", 100, 110, 95, 100, 0.01, 0.01, 1000.0, -50.0, -50.0, true)
	if math.Abs(cPnl-900.0) > 1e-9 || math.Abs(cR-1.8) > 1e-9 {
		t.Fatalf("cent net mismatch: pnl=%v r=%v", cPnl, cR)
	}
}
