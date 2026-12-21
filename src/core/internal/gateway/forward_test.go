package gateway

import "testing"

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
