package brokerconfig

import (
	"testing"
	"time"
)

func TestEffectiveOffsetTracksUsDst(t *testing.T) {
	s := Settings{
		TradingMode:     "NORMAL",
		TZOffsetSeconds: 7200,
		TZDSTZone:       "America/New_York",
	}
	if err := Validate(s); err != nil {
		t.Fatalf("validate: %v", err)
	}
	winter := time.Date(2026, 12, 22, 10, 15, 0, 0, time.UTC)
	summer := time.Date(2026, 7, 24, 6, 0, 0, 0, time.UTC)
	if got := EffectiveOffset(s, winter); got != 7200 {
		t.Fatalf("winter offset = %d, want 7200", got)
	}
	if got := EffectiveOffset(s, summer); got != 10800 {
		t.Fatalf("summer offset = %d, want 10800", got)
	}
}

func TestValidateRejectsInvalidSettings(t *testing.T) {
	for _, s := range []Settings{
		{TradingMode: "YOLO"},
		{TradingMode: "NORMAL", TZOffsetSeconds: 15 * 3600},
		{TradingMode: "NORMAL", TZOffsetSeconds: 90},
		{TradingMode: "NORMAL", TZDSTZone: "Mars/Olympus"},
	} {
		if err := Validate(s); err == nil {
			t.Fatalf("expected validation error for %+v", s)
		}
	}
}
