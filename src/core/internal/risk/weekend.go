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

// SchedulePolicy controls DST-aware America/New_York pre-close guardrails.
type SchedulePolicy struct {
	// NoWeekendHolding blocks entries Fri 16:00 ET .. Sun 17:00 ET and flattens
	// from Fri 16:45 ET through Sun 17:00 ET.
	NoWeekendHolding bool
	// NoOvernightHolding blocks entries 16:00 ET .. 18:00 ET daily and flattens
	// from 16:45 ET (15m before USTEC/XAUUSD 17:00 ET daily close / MT5 rollover)
	// through 18:00 ET daily.
	NoOvernightHolding bool
}

// WeekendStatus describes schedule-based cutoff/flatten enforcement for a UTC instant.
type WeekendStatus struct {
	// BlockEntry is true when new entries must be rejected.
	BlockEntry bool
	// ShouldFlatten is true when open positions must be flattened.
	ShouldFlatten bool
	// ForceFlatten is true from 16:55 ET onward (5m before 17:00 ET close),
	// bypassing the 35-second Quick Strike wait so positions never cross close.
	ForceFlatten bool
	// Reason is the machine-readable entry denial code when BlockEntry is true.
	Reason string
	// FlattenReason is the exit reason recorded on auto-flattened trades.
	FlattenReason string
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
				FlattenReason: "weekend-flatten",
			}
		}
		if mins >= 16*60+45 {
			return WeekendStatus{
				BlockEntry:    true,
				ShouldFlatten: true,
				ForceFlatten:  false,
				Reason:        "risk:weekend-no-holding",
				FlattenReason: "weekend-flatten",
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
			FlattenReason: "weekend-flatten",
		}
	case time.Sunday:
		if mins < 17*60 {
			return WeekendStatus{
				BlockEntry:    true,
				ShouldFlatten: true,
				ForceFlatten:  true,
				Reason:        "risk:weekend-no-holding",
				FlattenReason: "weekend-flatten",
			}
		}
	}
	return WeekendStatus{}
}

// DailyCloseWindow evaluates the DST-aware America/New_York daily pre-close
// window aligned to USTEC/XAUUSD 17:00 ET market close (and MT5 00:00 server
// rollover):
//   - 16:00..17:59 ET: block new entries ("risk:daily-preclose-cutoff")
//   - 16:45..17:59 ET: auto-flatten (15 minutes before 17:00 ET close)
//   - 16:55..17:59 ET: force-flatten (bypasses 35s Quick Strike floor)
//
// Applies all 7 days so 24/7 instruments like BTCUSD never cross daily rollover.
func DailyCloseWindow(now time.Time) WeekendStatus {
	if now.IsZero() {
		return WeekendStatus{
			BlockEntry: true,
			Reason:     "state:clock-missing",
		}
	}
	ny := now.UTC().In(nyLocation)
	mins := ny.Hour()*60 + ny.Minute()

	if mins >= 16*60+55 && mins < 18*60 {
		return WeekendStatus{
			BlockEntry:    true,
			ShouldFlatten: true,
			ForceFlatten:  true,
			Reason:        "risk:daily-preclose-cutoff",
			FlattenReason: "daily-preclose-flatten",
		}
	}
	if mins >= 16*60+45 && mins < 18*60 {
		return WeekendStatus{
			BlockEntry:    true,
			ShouldFlatten: true,
			ForceFlatten:  false,
			Reason:        "risk:daily-preclose-cutoff",
			FlattenReason: "daily-preclose-flatten",
		}
	}
	if mins >= 16*60 && mins < 18*60 {
		return WeekendStatus{
			BlockEntry:    true,
			ShouldFlatten: false,
			ForceFlatten:  false,
			Reason:        "risk:daily-preclose-cutoff",
		}
	}
	return WeekendStatus{}
}

// ScheduleWindow evaluates the combined weekend and daily pre-close policy.
// When neither guardrail is enabled it returns an empty (unblocked) status.
// When either guardrail is enabled and now is zero, it fails closed on entry.
func ScheduleWindow(now time.Time, policy SchedulePolicy) WeekendStatus {
	if !policy.NoWeekendHolding && !policy.NoOvernightHolding {
		return WeekendStatus{}
	}
	if now.IsZero() {
		return WeekendStatus{
			BlockEntry: true,
			Reason:     "state:clock-missing",
		}
	}
	var ws, ds, hs WeekendStatus
	if policy.NoWeekendHolding {
		ws = WeekendWindow(now)
	}
	if policy.NoOvernightHolding {
		ds = DailyCloseWindow(now)
	}
	hs = HolidayWindow(now)
	out := WeekendStatus{
		BlockEntry:    ws.BlockEntry || ds.BlockEntry || hs.BlockEntry,
		ShouldFlatten: ws.ShouldFlatten || ds.ShouldFlatten || hs.ShouldFlatten,
		ForceFlatten:  ws.ForceFlatten || ds.ForceFlatten || hs.ForceFlatten,
	}
	switch {
	case hs.BlockEntry:
		out.Reason = hs.Reason
	case ws.BlockEntry:
		out.Reason = ws.Reason
	case ds.BlockEntry:
		out.Reason = ds.Reason
	}
	switch {
	case hs.ShouldFlatten:
		out.FlattenReason = hs.FlattenReason
	case ws.ShouldFlatten:
		out.FlattenReason = ws.FlattenReason
	case ds.ShouldFlatten:
		out.FlattenReason = ds.FlattenReason
	}
	return out
}
