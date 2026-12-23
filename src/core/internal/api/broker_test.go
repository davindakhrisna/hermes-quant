package api

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestFormatUTCOffset(t *testing.T) {
	cases := map[int]string{
		0:      "UTC+0",
		7200:   "UTC+2",
		10800:  "UTC+3",
		-18000: "UTC-5",
		19800:  "UTC+5:30",
		-12600: "UTC-3:30",
	}
	for seconds, want := range cases {
		if got := formatUTCOffset(seconds); got != want {
			t.Fatalf("formatUTCOffset(%d) = %q, want %q", seconds, got, want)
		}
	}
}

func TestEvaluateBrokerClockMatchesConfiguredOffset(t *testing.T) {
	now := time.Date(2026, 12, 22, 9, 0, 0, 0, time.UTC)
	result := evaluateBrokerClock(now.Unix()+7200, now, 7200)
	if result.Skew == nil || *result.Skew != 0 {
		t.Fatalf("skew = %v, want 0", result.Skew)
	}
	if result.Detected == nil || *result.Detected != 7200 {
		t.Fatalf("detected = %v, want 7200", result.Detected)
	}
	if result.Warning != nil {
		t.Fatalf("unexpected warning: %+v", result.Warning)
	}
}

func TestEvaluateBrokerClockWarnsOnTimezoneMismatch(t *testing.T) {
	now := time.Date(2026, 12, 22, 9, 0, 0, 0, time.UTC)
	result := evaluateBrokerClock(now.Unix()+7200, now, 0)
	if result.Detected == nil || *result.Detected != 7200 {
		t.Fatalf("detected = %v, want 7200", result.Detected)
	}
	if result.Warning == nil || result.Warning.Code != "timezone_mismatch" || result.Warning.Severity != "warning" {
		t.Fatalf("warning = %+v, want timezone_mismatch warning", result.Warning)
	}
	if !strings.Contains(result.Warning.Message, "UTC+2") || !strings.Contains(result.Warning.Message, "UTC+0") {
		t.Fatalf("warning message missing offsets: %q", result.Warning.Message)
	}
}

func TestEvaluateBrokerClockSummerMismatchDetectsDstOffset(t *testing.T) {
	now := time.Date(2026, 7, 24, 9, 0, 0, 0, time.UTC)
	result := evaluateBrokerClock(now.Unix()+10800, now, 7200)
	if result.Detected == nil || *result.Detected != 10800 {
		t.Fatalf("detected = %v, want 10800", result.Detected)
	}
	if result.Warning == nil || result.Warning.Code != "timezone_mismatch" {
		t.Fatalf("warning = %+v, want timezone_mismatch", result.Warning)
	}
}

func TestEvaluateBrokerClockStaleTickIsInformational(t *testing.T) {
	now := time.Date(2026, 12, 22, 9, 0, 0, 0, time.UTC)
	result := evaluateBrokerClock(now.Add(-48*time.Hour).Unix(), now, 7200)
	if result.Detected != nil {
		t.Fatalf("detected = %v, want nil for stale tick", result.Detected)
	}
	if result.Warning == nil || result.Warning.Code != "broker_clock_unverified" || result.Warning.Severity != "info" {
		t.Fatalf("warning = %+v, want broker_clock_unverified info", result.Warning)
	}
}

func TestBarTimestampWarning(t *testing.T) {
	now := time.Date(2026, 12, 22, 9, 0, 0, 0, time.UTC)
	ok := now.Add(-15 * time.Minute)
	if warning := barTimestampWarning(&ok, now); warning != nil {
		t.Fatalf("unexpected warning for current bar: %+v", warning)
	}
	future := now.Add(2 * time.Hour)
	warning := barTimestampWarning(&future, now)
	if warning == nil || warning.Code != "bar_timestamp_ahead" || warning.Severity != "error" {
		t.Fatalf("warning = %+v, want bar_timestamp_ahead error", warning)
	}
}

func TestBrokerSettingsRejectsMalformedJSON(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	h := New(nil, nil, nil, nil)

	req := httptest.NewRequest(http.MethodPost, "/api/broker/settings", bytes.NewBufferString(`{bad json`))
	req.Header.Set("X-Admin-Token", "secret-human-token")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("malformed broker settings payload: expected 400, got %d (%s)", rec.Code, rec.Body.String())
	}
}
