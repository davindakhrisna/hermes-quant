package gateway

import (
	"testing"
	"time"
)

func TestBuildSessionCrossMidnightAnd24x7AcrossDst(t *testing.T) {
	// Cross-midnight window 22:00-02:00 UTC in winter and summer
	cfgOvernight := WorkspaceConfig{
		SessionStartUTC: "22:00",
		SessionEndUTC:   "02:00",
	}
	for _, date := range []time.Time{
		time.Date(2026, 1, 15, 0, 0, 0, 0, time.UTC),
		time.Date(2026, 7, 15, 0, 0, 0, 0, time.UTC),
	} {
		at0100 := time.Date(date.Year(), date.Month(), date.Day(), 1, 0, 0, 0, time.UTC)
		s1, err := buildSession(cfgOvernight, at0100)
		if err != nil || !s1.Contains(at0100) {
			t.Fatalf("%s 01:00 UTC must be inside 22:00-02:00: session=%+v err=%v", date.Format("2006-01-02"), s1, err)
		}

		at0200 := time.Date(date.Year(), date.Month(), date.Day(), 2, 0, 0, 0, time.UTC)
		s2, err := buildSession(cfgOvernight, at0200)
		if err != nil || s2.Contains(at0200) {
			t.Fatalf("%s 02:00 UTC must be outside 22:00-02:00: session=%+v err=%v", date.Format("2006-01-02"), s2, err)
		}

		at2300 := time.Date(date.Year(), date.Month(), date.Day(), 23, 0, 0, 0, time.UTC)
		s3, err := buildSession(cfgOvernight, at2300)
		if err != nil || !s3.Contains(at2300) {
			t.Fatalf("%s 23:00 UTC must be inside 22:00-02:00: session=%+v err=%v", date.Format("2006-01-02"), s3, err)
		}
	}

	// 24/7 continuous BTCUSD session 00:00-00:00
	cfg247 := WorkspaceConfig{SessionStartUTC: "00:00", SessionEndUTC: "00:00"}
	for _, hour := range []int{0, 12, 23} {
		ts := time.Date(2026, 12, 6, hour, 59, 59, 0, time.UTC)
		s, err := buildSession(cfg247, ts)
		if err != nil || !s.Contains(ts) {
			t.Fatalf("24/7 session must contain %v: session=%+v err=%v", ts, s, err)
		}
	}
}

func TestValidateSupportsM30AndD1(t *testing.T) {
	for _, tf := range []string{"M1", "M5", "M15", "M30", "H1", "H4", "D1"} {
		cfg := WorkspaceConfig{
			Instrument:      "BTCUSD",
			BrokerSymbol:    "BTCUSDm",
			Timeframe:       tf,
			SessionStartUTC: "00:00",
			SessionEndUTC:   "00:00",
			TargetWR:        45,
			TargetRR:        1.5,
			DailyDDPct:      5,
			StrategyFamily:  "donchian-breakout",
		}
		if err := cfg.Validate(); err != nil {
			t.Fatalf("expected timeframe %s to be valid: %v", tf, err)
		}
	}
}
