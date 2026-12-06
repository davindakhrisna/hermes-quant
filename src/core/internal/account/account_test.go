package account

import (
	"testing"
	"time"
)

func TestTradingDayStartBoundariesAndDst(t *testing.T) {
	for _, month := range []time.Month{time.January, time.July} {
		beforeOpen := time.Date(2026, month, 15, 6, 59, 0, 0, time.UTC)
		wantPrev := time.Date(2026, month, 14, 7, 0, 0, 0, time.UTC)
		if got := TradingDayStart("07:00", beforeOpen); !got.Equal(wantPrev) {
			t.Fatalf("month %v before open: got %v, want %v", month, got, wantPrev)
		}

		atOpen := time.Date(2026, month, 15, 7, 0, 0, 0, time.UTC)
		wantCurr := time.Date(2026, month, 15, 7, 0, 0, 0, time.UTC)
		if got := TradingDayStart("07:00", atOpen); !got.Equal(wantCurr) {
			t.Fatalf("month %v at open: got %v, want %v", month, got, wantCurr)
		}
	}

	// Year rollover on 24/7 BTCUSD (00:00 UTC)
	newYear := time.Date(2027, time.January, 1, 0, 5, 0, 0, time.UTC)
	wantNewYear := time.Date(2027, time.January, 1, 0, 0, 0, 0, time.UTC)
	if got := TradingDayStart("00:00", newYear); !got.Equal(wantNewYear) {
		t.Fatalf("year rollover: got %v, want %v", got, wantNewYear)
	}
}
