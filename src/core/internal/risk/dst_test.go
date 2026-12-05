package risk

import (
	"testing"
	"time"
)

// The schedule is UTC, so a 07:00-16:00 window must behave identically in
// winter and summer; only the wall clock of the trader changes.
func TestSessionIsUtcAcrossDst(t *testing.T) {
	for _, date := range []time.Time{
		time.Date(2026, 1, 15, 0, 0, 0, 0, time.UTC),
		time.Date(2026, 7, 15, 0, 0, 0, 0, time.UTC),
	} {
		start := time.Date(date.Year(), date.Month(), date.Day(), 7, 0, 0, 0, time.UTC)
		window := Session{Start: start, End: start.Add(9 * time.Hour)}
		inside := time.Date(date.Year(), date.Month(), date.Day(), 13, 0, 0, 0, time.UTC)
		before := time.Date(date.Year(), date.Month(), date.Day(), 5, 0, 0, 0, time.UTC)
		if !window.Contains(inside) {
			t.Fatalf("%s: 13:00 UTC should be inside the window", date.Format("2006-01-02"))
		}
		if window.Contains(before) {
			t.Fatalf("%s: 05:00 UTC should be outside the window", date.Format("2006-01-02"))
		}
	}
}
