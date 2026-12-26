package risk

import (
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"
)

type HolidayKind string

const (
	HolidayKindNone       HolidayKind = ""
	HolidayKindFullClose  HolidayKind = "full_close"
	HolidayKindEarlyClose HolidayKind = "early_close"
)

type HolidayInfo struct {
	Name         string      `json:"name,omitempty"`
	Kind         HolidayKind `json:"kind,omitempty"`
	EarlyCloseET string      `json:"early_close_et,omitempty"`
	CloseHourET  int         `json:"-"`
	CloseMinET   int         `json:"-"`
}

type MarketClosure struct {
	Closed       bool        `json:"closed"`
	Reason       string      `json:"reason,omitempty"`
	HolidayName  string      `json:"holiday_name,omitempty"`
	HolidayKind  HolidayKind `json:"holiday_kind,omitempty"`
	EarlyCloseET string      `json:"early_close_et,omitempty"`
}

// EasterSunday computes Gregorian Easter Sunday for any year >= 1583 using the
// Meeus/Jones/Butcher algorithm.
func EasterSunday(year int) time.Time {
	a := year % 19
	b := year / 100
	c := year % 100
	d := b / 4
	e := b % 4
	f := (b + 8) / 25
	g := (b - f + 1) / 3
	h := (19*a + b - d - g + 15) % 30
	i := c / 4
	k := c % 4
	l := (32 + 2*e + 2*i - h - k) % 7
	m := (a + 11*h + 22*l) / 451
	month := (h + l - 7*m + 114) / 31
	day := ((h + l - 7*m + 114) % 31) + 1
	return time.Date(year, time.Month(month), day, 0, 0, 0, 0, nyLocation)
}

func observedDate(year int, month time.Month, day int) time.Time {
	t := time.Date(year, month, day, 0, 0, 0, 0, nyLocation)
	switch t.Weekday() {
	case time.Saturday:
		return t.AddDate(0, 0, -1)
	case time.Sunday:
		return t.AddDate(0, 0, 1)
	default:
		return t
	}
}

func nthWeekday(year int, month time.Month, wd time.Weekday, nth int) time.Time {
	first := time.Date(year, month, 1, 0, 0, 0, 0, nyLocation)
	offset := (int(wd) - int(first.Weekday()) + 7) % 7
	return first.AddDate(0, 0, offset+(nth-1)*7)
}

func lastWeekday(year int, month time.Month, wd time.Weekday) time.Time {
	last := time.Date(year, month+1, 0, 0, 0, 0, 0, nyLocation)
	offset := (int(last.Weekday()) - int(wd) + 7) % 7
	return last.AddDate(0, 0, -offset)
}

func sameDate(a, b time.Time) bool {
	return a.Year() == b.Year() && a.Month() == b.Month() && a.Day() == b.Day()
}

// LookupMarketHoliday returns dynamic US / CME equity-index & metals holiday
// info for the New York calendar date of now, merged with any custom entries
// in MARKET_HOLIDAYS (comma-separated YYYY-MM-DD or YYYY-MM-DD=HH:MM ET).
func LookupMarketHoliday(now time.Time) HolidayInfo {
	return lookupMarketHolidayWithCustom(now, os.Getenv("MARKET_HOLIDAYS"))
}

func lookupMarketHolidayWithCustom(now time.Time, customRaw string) HolidayInfo {
	if now.IsZero() {
		return HolidayInfo{}
	}
	ny := now.UTC().In(nyLocation)
	dateKey := ny.Format("2006-01-02")

	if info, ok := parseCustomHoliday(dateKey, customRaw); ok {
		return info
	}

	y := ny.Year()
	day := time.Date(y, ny.Month(), ny.Day(), 0, 0, 0, 0, nyLocation)

	// Full-day US / CME / NYSE closures (including observed dates, plus Dec 31
	// when next year's Jan 1 falls on Saturday).
	if sameDate(day, observedDate(y, time.January, 1)) || sameDate(day, observedDate(y+1, time.January, 1)) {
		return HolidayInfo{Name: "New Year's Day", Kind: HolidayKindFullClose}
	}
	if sameDate(day, EasterSunday(y).AddDate(0, 0, -2)) {
		return HolidayInfo{Name: "Good Friday", Kind: HolidayKindFullClose}
	}
	if sameDate(day, observedDate(y, time.July, 4)) {
		return HolidayInfo{Name: "Independence Day", Kind: HolidayKindFullClose}
	}
	if sameDate(day, observedDate(y, time.December, 25)) {
		return HolidayInfo{Name: "Christmas Day", Kind: HolidayKindFullClose}
	}

	// Early-close US / CME equity index & metals sessions (conservative 13:00 ET
	// close floor so auto-flatten triggers at 12:45 ET / force at 12:55 ET).
	early := func(name string) HolidayInfo {
		return HolidayInfo{
			Name:         name,
			Kind:         HolidayKindEarlyClose,
			EarlyCloseET: "13:00",
			CloseHourET:  13,
			CloseMinET:   0,
		}
	}
	if sameDate(day, nthWeekday(y, time.January, time.Monday, 3)) {
		return early("Martin Luther King Jr. Day")
	}
	if sameDate(day, nthWeekday(y, time.February, time.Monday, 3)) {
		return early("Presidents' Day")
	}
	if sameDate(day, lastWeekday(y, time.May, time.Monday)) {
		return early("Memorial Day")
	}
	if sameDate(day, observedDate(y, time.June, 19)) {
		return early("Juneteenth")
	}
	// July 3 is an early close when it is a weekday and not itself the observed July 4 holiday.
	if ny.Month() == time.July && ny.Day() == 3 && ny.Weekday() >= time.Monday && ny.Weekday() <= time.Thursday {
		return early("Independence Day Eve")
	}
	if sameDate(day, nthWeekday(y, time.September, time.Monday, 1)) {
		return early("Labor Day")
	}
	thanksgiving := nthWeekday(y, time.November, time.Thursday, 4)
	if sameDate(day, thanksgiving) {
		return early("Thanksgiving Day")
	}
	if sameDate(day, thanksgiving.AddDate(0, 0, 1)) {
		return early("Day After Thanksgiving")
	}
	// Dec 24 is an early close on Mon-Thu (when Dec 25 is Sat, Dec 24 was already matched above as full close).
	if ny.Month() == time.December && ny.Day() == 24 && ny.Weekday() >= time.Monday && ny.Weekday() <= time.Thursday {
		return early("Christmas Eve")
	}
	return HolidayInfo{}
}

func parseCustomHoliday(dateKey, raw string) (HolidayInfo, bool) {
	if strings.TrimSpace(raw) == "" {
		return HolidayInfo{}, false
	}
	for _, token := range strings.Split(raw, ",") {
		entry := strings.TrimSpace(token)
		if entry == "" {
			continue
		}
		if entry == dateKey {
			return HolidayInfo{Name: "Custom Market Holiday", Kind: HolidayKindFullClose}, true
		}
		if d, hm, ok := strings.Cut(entry, "="); ok && strings.TrimSpace(d) == dateKey {
			parts := strings.Split(strings.TrimSpace(hm), ":")
			if len(parts) == 2 {
				h, err1 := strconv.Atoi(parts[0])
				m, err2 := strconv.Atoi(parts[1])
				if err1 == nil && err2 == nil && h >= 1 && h <= 23 && m >= 0 && m <= 59 {
					return HolidayInfo{
						Name:         "Custom Early Close",
						Kind:         HolidayKindEarlyClose,
						EarlyCloseET: fmt.Sprintf("%02d:%02d", h, m),
						CloseHourET:  h,
						CloseMinET:   m,
					}, true
				}
			}
		}
	}
	return HolidayInfo{}, false
}

// HolidayWindow evaluates entry blocking and pre-close auto-flatten on US / CME
// full-day holidays and early-close days in America/New_York time.
func HolidayWindow(now time.Time) WeekendStatus {
	if now.IsZero() {
		return WeekendStatus{BlockEntry: true, Reason: "state:clock-missing"}
	}
	info := LookupMarketHoliday(now)
	if info.Kind == HolidayKindNone {
		return WeekendStatus{}
	}
	ny := now.UTC().In(nyLocation)
	mins := ny.Hour()*60 + ny.Minute()

	if info.Kind == HolidayKindFullClose {
		// Full holiday: block & flatten from 00:00 ET until 18:00 ET reopen
		// (if it falls on Friday, WeekendWindow takes over at 16:00 ET through Sunday 17:00 ET).
		if mins < 18*60 {
			return WeekendStatus{
				BlockEntry:    true,
				ShouldFlatten: true,
				ForceFlatten:  true,
				Reason:        "risk:market-holiday",
				FlattenReason: "holiday-flatten",
			}
		}
		return WeekendStatus{}
	}

	// Early-close holiday (e.g., Christmas Eve 13:00 ET, Black Friday 13:00 ET):
	//   - [close-60m, 18:00 ET): block new entries
	//   - [close-15m, 18:00 ET): auto-flatten
	//   - [close-5m,  18:00 ET): force-flatten (bypasses 35s Quick Strike wait)
	closeMins := info.CloseHourET*60 + info.CloseMinET
	blockStart := closeMins - 60
	flattenStart := closeMins - 15
	forceStart := closeMins - 5
	if mins >= forceStart && mins < 18*60 {
		return WeekendStatus{
			BlockEntry:    true,
			ShouldFlatten: true,
			ForceFlatten:  true,
			Reason:        "risk:holiday-early-close",
			FlattenReason: "holiday-early-close-flatten",
		}
	}
	if mins >= flattenStart && mins < 18*60 {
		return WeekendStatus{
			BlockEntry:    true,
			ShouldFlatten: true,
			ForceFlatten:  false,
			Reason:        "risk:holiday-early-close",
			FlattenReason: "holiday-early-close-flatten",
		}
	}
	if mins >= blockStart && mins < 18*60 {
		return WeekendStatus{
			BlockEntry: true,
			Reason:     "risk:holiday-early-close",
		}
	}
	return WeekendStatus{}
}

// MarketClosedStatus reports whether US equity index / FX CFD markets are
// currently closed (weekend, full holiday, post-early-close, or daily 17:00-18:00 ET rollover).
// Used by broker clock validation and health checks to avoid false-positive
// timezone mismatch and stale-bar alerts while feeds are frozen.
func MarketClosedStatus(now time.Time) MarketClosure {
	if now.IsZero() {
		return MarketClosure{Closed: true, Reason: "clock_missing"}
	}
	ny := now.UTC().In(nyLocation)
	mins := ny.Hour()*60 + ny.Minute()

	info := LookupMarketHoliday(now)

	// Weekend: Friday 17:00 ET through Sunday 17:00 ET.
	switch ny.Weekday() {
	case time.Friday:
		if mins >= 17*60 {
			return MarketClosure{
				Closed:      true,
				Reason:      "weekend",
				HolidayName: info.Name,
				HolidayKind: info.Kind,
			}
		}
	case time.Saturday:
		return MarketClosure{
			Closed:      true,
			Reason:      "weekend",
			HolidayName: info.Name,
			HolidayKind: info.Kind,
		}
	case time.Sunday:
		if mins < 17*60 {
			return MarketClosure{
				Closed:      true,
				Reason:      "weekend",
				HolidayName: info.Name,
				HolidayKind: info.Kind,
			}
		}
	}

	if info.Kind == HolidayKindFullClose && mins < 18*60 {
		return MarketClosure{
			Closed:      true,
			Reason:      "holiday",
			HolidayName: info.Name,
			HolidayKind: info.Kind,
		}
	}
	if info.Kind == HolidayKindEarlyClose {
		closeMins := info.CloseHourET*60 + info.CloseMinET
		if mins >= closeMins && mins < 18*60 {
			return MarketClosure{
				Closed:       true,
				Reason:       "holiday_early_close",
				HolidayName:  info.Name,
				HolidayKind:  info.Kind,
				EarlyCloseET: info.EarlyCloseET,
			}
		}
	}
	if mins >= 17*60 && mins < 18*60 {
		return MarketClosure{
			Closed:       true,
			Reason:       "daily_rollover",
			HolidayName:  info.Name,
			HolidayKind:  info.Kind,
			EarlyCloseET: info.EarlyCloseET,
		}
	}
	return MarketClosure{
		Closed:       false,
		HolidayName:  info.Name,
		HolidayKind:  info.Kind,
		EarlyCloseET: info.EarlyCloseET,
	}
}
