package risk

import (
	"testing"
	"time"
)

func TestEasterAndGoodFridayMultiYear(t *testing.T) {
	cases := []struct {
		year       int
		goodFriday string
	}{
		{2026, "2026-04-03"},
		{2027, "2027-03-26"},
		{2028, "2028-04-14"},
		{2029, "2029-03-30"},
	}
	for _, tc := range cases {
		gf := EasterSunday(tc.year).AddDate(0, 0, -2).Format("2006-01-02")
		if gf != tc.goodFriday {
			t.Fatalf("Good Friday %d = %s, want %s", tc.year, gf, tc.goodFriday)
		}
		utcNoon := time.Date(tc.year, EasterSunday(tc.year).AddDate(0, 0, -2).Month(), EasterSunday(tc.year).AddDate(0, 0, -2).Day(), 15, 0, 0, 0, time.UTC)
		info := lookupMarketHolidayWithCustom(utcNoon, "")
		if info.Kind != HolidayKindFullClose || info.Name != "Good Friday" {
			t.Fatalf("%d Good Friday lookup = %+v", tc.year, info)
		}
	}
}

func TestChristmasEveEarlyCloseAndChristmasDayFullCloseWinterDST(t *testing.T) {
	// 2026-12-24 (Thursday, EST = UTC-5): Christmas Eve early close 13:00 ET (18:00 UTC).
	openTime := time.Date(2026, 12, 24, 16, 30, 0, 0, time.UTC) // 11:30 ET
	if st := HolidayWindow(openTime); st.BlockEntry || st.ShouldFlatten {
		t.Fatalf("11:30 ET Christmas Eve should allow entries, got %+v", st)
	}
	blockTime := time.Date(2026, 12, 24, 17, 15, 0, 0, time.UTC) // 12:15 ET
	if st := HolidayWindow(blockTime); !st.BlockEntry || st.ShouldFlatten || st.Reason != "risk:holiday-early-close" {
		t.Fatalf("12:15 ET Christmas Eve should block only, got %+v", st)
	}
	flattenTime := time.Date(2026, 12, 24, 17, 50, 0, 0, time.UTC) // 12:50 ET
	if st := HolidayWindow(flattenTime); !st.BlockEntry || !st.ShouldFlatten || st.ForceFlatten {
		t.Fatalf("12:50 ET Christmas Eve should soft-flatten, got %+v", st)
	}
	forceTime := time.Date(2026, 12, 24, 17, 56, 0, 0, time.UTC) // 12:56 ET
	if st := HolidayWindow(forceTime); !st.BlockEntry || !st.ShouldFlatten || !st.ForceFlatten {
		t.Fatalf("12:56 ET Christmas Eve should force-flatten, got %+v", st)
	}
	postClose := time.Date(2026, 12, 24, 18, 30, 0, 0, time.UTC) // 13:30 ET
	mc := MarketClosedStatus(postClose)
	if !mc.Closed || mc.Reason != "holiday_early_close" || mc.HolidayName != "Christmas Eve" {
		t.Fatalf("13:30 ET Christmas Eve market status = %+v", mc)
	}

	// 2026-12-25 (Friday, EST = UTC-5): Christmas Day full close.
	xmas := time.Date(2026, 12, 25, 15, 0, 0, 0, time.UTC) // 10:00 ET
	if st := HolidayWindow(xmas); !st.BlockEntry || !st.ShouldFlatten || !st.ForceFlatten || st.Reason != "risk:market-holiday" {
		t.Fatalf("Christmas Day should block and force-flatten, got %+v", st)
	}
	if mc := MarketClosedStatus(xmas); !mc.Closed || mc.Reason != "holiday" || mc.HolidayName != "Christmas Day" {
		t.Fatalf("Christmas Day market status = %+v", mc)
	}
}

func TestSummerDSTIndependenceDayAndObservedShifts(t *testing.T) {
	// 2026-07-04 is Saturday -> observed on Friday 2026-07-03 (EDT = UTC-4).
	obsJuly4 := time.Date(2026, 7, 3, 14, 0, 0, 0, time.UTC) // 10:00 EDT
	info := lookupMarketHolidayWithCustom(obsJuly4, "")
	if info.Kind != HolidayKindFullClose || info.Name != "Independence Day" {
		t.Fatalf("2026-07-03 observed July 4 = %+v", info)
	}

	// 2027-07-04 is Sunday -> observed on Monday 2027-07-05 (EDT = UTC-4).
	obs2027 := time.Date(2027, 7, 5, 14, 0, 0, 0, time.UTC)
	if info := lookupMarketHolidayWithCustom(obs2027, ""); info.Kind != HolidayKindFullClose || info.Name != "Independence Day" {
		t.Fatalf("2027-07-05 observed July 4 = %+v", info)
	}

	// 2028-01-01 is Saturday -> observed on Friday 2027-12-31.
	obsNY2028 := time.Date(2027, 12, 31, 15, 0, 0, 0, time.UTC)
	if info := lookupMarketHolidayWithCustom(obsNY2028, ""); info.Kind != HolidayKindFullClose || info.Name != "New Year's Day" {
		t.Fatalf("2027-12-31 observed New Year 2028 = %+v", info)
	}

	// 2026-07-07 (normal summer weekday, 10:00 EDT = 14:00 UTC) must be open.
	normalSummer := time.Date(2026, 7, 7, 14, 0, 0, 0, time.UTC)
	if mc := MarketClosedStatus(normalSummer); mc.Closed {
		t.Fatalf("normal summer weekday reported closed: %+v", mc)
	}
}

func TestCustomMarketHolidaysFullAndEarlyClose(t *testing.T) {
	dFull := time.Date(2026, 8, 12, 14, 0, 0, 0, time.UTC)
	info := lookupMarketHolidayWithCustom(dFull, "2026-08-12, 2026-08-13=12:00")
	if info.Kind != HolidayKindFullClose {
		t.Fatalf("custom full holiday = %+v", info)
	}
	dEarly := time.Date(2026, 8, 13, 16, 10, 0, 0, time.UTC) // 12:10 EDT
	infoEarly := lookupMarketHolidayWithCustom(dEarly, "2026-08-12, 2026-08-13=12:00")
	if infoEarly.Kind != HolidayKindEarlyClose || infoEarly.EarlyCloseET != "12:00" {
		t.Fatalf("custom early close = %+v", infoEarly)
	}
}
