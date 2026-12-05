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
