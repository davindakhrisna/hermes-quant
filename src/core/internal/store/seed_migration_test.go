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
