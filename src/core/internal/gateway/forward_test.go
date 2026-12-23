package gateway

import (
	"testing"
	"time"
)

func TestAutoLiveEligible(t *testing.T) {
	cases := []struct {
		name          string
		allowLive     bool
		halted        bool
		openPositions int
		executionMode string
		want          bool
	}{
		{"auto mode eligible", true, false, 0, "auto", true},
		{"full mode eligible", true, false, 0, "full", true},
		{"live disabled", false, false, 0, "auto", false},
		{"account halted", true, true, 0, "auto", false},
		{"open positions", true, false, 1, "auto", false},
		{"assist mode stays paper", true, false, 0, "assist", false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got := autoLiveEligible(tc.allowLive, tc.halted, tc.openPositions, tc.executionMode)
			if got != tc.want {
				t.Fatalf("autoLiveEligible(%v, %v, %d, %q) = %v, want %v",
					tc.allowLive, tc.halted, tc.openPositions, tc.executionMode, got, tc.want)
			}
		})
	}
}

func TestPauseAgeElapsedRequiresFullSixtyDays(t *testing.T) {
	paused := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	if pauseAgeElapsed(paused.Add(ForwardTestDuration-time.Second), paused) {
		t.Fatal("59d23h59m59s must not clear a safety pause")
	}
	if !pauseAgeElapsed(paused.Add(ForwardTestDuration), paused) {
		t.Fatal("full 60 days must allow resume")
	}
	if pauseAgeElapsed(paused.Add(ForwardTestDuration*2), time.Time{}) {
		t.Fatal("zero paused_at must not allow resume")
	}
}
