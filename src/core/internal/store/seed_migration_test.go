package store

import (
	"os"
	"strings"
	"testing"
)

func TestNewsCalendarSeedMigrationIsSelfContained(t *testing.T) {
	raw, err := os.ReadFile("migrations/027_seed_news_calendar.sql")
	if err != nil {
		t.Fatalf("read seed migration: %v", err)
	}
	sql := string(raw)
	if got := strings.Count(sql, ", 'forexfactory_hf_2007_2025')"); got != 13067 {
		t.Fatalf("seed migration events = %d, want 13067", got)
	}
	for _, want := range []string{
		"news_calendar_coverage_unique",
		"2007-01-01T00:00:00+00:00",
		"2025-04-08T00:00:00+00:00",
	} {
		if !strings.Contains(sql, want) {
			t.Fatalf("seed migration missing %q", want)
		}
	}
}

func TestAllowLiveDefaultMigrationStaysFailClosed(t *testing.T) {
	raw, err := os.ReadFile("migrations/042_allow_live_default_false.sql")
	if err != nil {
		t.Fatalf("read allow_live migration: %v", err)
	}
	sql := strings.ToLower(string(raw))
	if !strings.Contains(sql, "alter table account_guardrails alter column allow_live set default false") {
		t.Fatalf("042 migration must restore allow_live default false: %s", sql)
	}
	if strings.Contains(sql, "update ") {
		t.Fatalf("042 migration must not rewrite existing rows: %s", sql)
	}
	rejectRaw, err := os.ReadFile("migrations/043_intent_reject_reason.sql")
	if err != nil {
		t.Fatalf("read reject_reason migration: %v", err)
	}
	if !strings.Contains(string(rejectRaw), "reject_reason TEXT NOT NULL DEFAULT ''") {
		t.Fatalf("043 migration must add reject_reason: %s", string(rejectRaw))
	}
}
