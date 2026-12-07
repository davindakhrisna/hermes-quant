package risk

import (
	"fmt"
	"time"
	_ "time/tzdata"
)

var nyLocation *time.Location

func init() {
	loc, err := time.LoadLocation("America/New_York")
	if err != nil {
		panic(fmt.Sprintf("risk: failed to load America/New_York tzdata: %v", err))
	}
	nyLocation = loc
}

// WeekendStatus describes prop-firm weekend-holding enforcement for a given UTC instant.
type WeekendStatus struct {
	// BlockEntry is true from Friday 16:00 ET through Sunday 16:59 ET.
	BlockEntry bool
	// ShouldFlatten is true from Friday 16:45 ET through Sunday 16:59 ET.
	ShouldFlatten bool
	// ForceFlatten is true from Friday 16:55 ET through Sunday 16:59 ET,
	// bypassing the 35-second Quick Strike wait so positions never cross close.
	ForceFlatten bool
	// Reason is the machine-readable denial code when BlockEntry is true.
	Reason string
}

// WeekendWindow evaluates the DST-aware America/New_York weekend cutoff window
// for a UTC timestamp. A zero clock fails closed on entry.
func WeekendWindow(now time.Time) WeekendStatus {
	if now.IsZero() {
		return WeekendStatus{
			BlockEntry: true,
			Reason:     "state:clock-missing",
		}
	}
	ny := now.UTC().In(nyLocation)
	mins := ny.Hour()*60 + ny.Minute()

	switch ny.Weekday() {
	case time.Friday:
		if mins >= 16*60+55 {
			return WeekendStatus{
				BlockEntry:    true,
				ShouldFlatten: true,
				ForceFlatten:  true,
				Reason:        "risk:weekend-no-holding",
			}
		}
		if mins >= 16*60+45 {
			return WeekendStatus{
				BlockEntry:    true,
				ShouldFlatten: true,
				ForceFlatten:  false,
				Reason:        "risk:weekend-no-holding",
			}
		}
		if mins >= 16*60 {
			return WeekendStatus{
				BlockEntry:    true,
				ShouldFlatten: false,
				ForceFlatten:  false,
				Reason:        "risk:weekend-no-holding",
			}
		}
	case time.Saturday:
		return WeekendStatus{
			BlockEntry:    true,
			ShouldFlatten: true,
			ForceFlatten:  true,
			Reason:        "risk:weekend-no-holding",
		}
	case time.Sunday:
		if mins < 17*60 {
			return WeekendStatus{
				BlockEntry:    true,
				ShouldFlatten: true,
				ForceFlatten:  true,
				Reason:        "risk:weekend-no-holding",
			}
		}
	}
	return WeekendStatus{}
}
