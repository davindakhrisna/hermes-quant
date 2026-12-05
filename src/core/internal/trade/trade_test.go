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
