package api

import (
	"bytes"
	"context"
	"math"
	"net/http"
	"net/http/httptest"
	"testing"

	"hermes-quant/core/internal/gateway"
)

func TestAdminTokenEnforcedOnHumanOnlyRoutes(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	h := New(nil, nil, nil, nil)

	routes := []struct {
		method string
		path   string
		body   string
	}{
		{http.MethodPost, "/api/settings/live", `{"allow":true}`},
		{http.MethodPost, "/api/workspaces/2/activate", `{}`},
		{http.MethodPost, "/api/workspaces/2/clone", `{}`},
		{http.MethodPost, "/api/workspaces/2/trade-window", `{"session_start_utc":"07:00","session_end_utc":"16:00"}`},
		{http.MethodDelete, "/api/workspaces/2", ``},
		{http.MethodPost, "/api/positions/close-all", `{}`},
		{http.MethodPost, "/api/resume", `{}`},
		{http.MethodPost, "/api/broker/settings", `{"trading_mode":"NORMAL"}`},
		{http.MethodPost, "/api/canonical-symbols/refresh", `{}`},
		{http.MethodPost, "/api/canonical-symbols/XAUUSD", `{"broker_symbol":"XAUUSD"}`},
		{http.MethodPost, "/api/intents/1/resolve-unknown", `{"confirm_no_fill":true,"note":"verified no fill"}`},
	}
	for _, rt := range routes {
		req := httptest.NewRequest(rt.method, rt.path, bytes.NewBufferString(rt.body))
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusForbidden {
			t.Fatalf("%s %s without admin token: expected 403, got %d (%s)", rt.method, rt.path, rec.Code, rec.Body.String())
		}
	}
}

func TestResumeRejectsMalformedJSON(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	h := New(nil, nil, nil, nil)

	req := httptest.NewRequest(http.MethodPost, "/api/resume", bytes.NewBufferString(`{bad json`))
	req.Header.Set("X-Admin-Token", "secret-human-token")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("malformed resume payload: expected 400, got %d (%s)", rec.Code, rec.Body.String())
	}
}

func TestCheckAdminFailsClosedWithoutConfiguredToken(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "")
	h := New(nil, nil, nil, nil)
	for _, header := range []string{"", "anything"} {
		req := httptest.NewRequest(http.MethodPost, "/api/settings/live", bytes.NewBufferString(`{"allow":true}`))
		if header != "" {
			req.Header.Set("X-Admin-Token", header)
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusForbidden {
			t.Fatalf("admin route with empty configured token (header %q): expected 403, got %d", header, rec.Code)
		}
	}
}

func TestResumeRejectsNonAdminCallerControlledSource(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	h := New(nil, nil, nil, nil)
	for _, body := range []string{
		`{"source":"account-sync"}`,
		`{"source":"account-daily"}`,
		`{"source":"account-weekly"}`,
		`{"source":"broker-account"}`,
		`{"source":"human"}`,
		`{"source":""}`,
		`{}`,
	} {
		req := httptest.NewRequest(http.MethodPost, "/api/resume", bytes.NewBufferString(body))
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusForbidden {
			t.Fatalf("resume body %s without admin token: expected 403, got %d (%s)", body, rec.Code, rec.Body.String())
		}
	}
	if !resumeSourceAllowedWithoutAdmin("news") {
		t.Fatal("fixed non-privileged news source must remain allowed for the news service")
	}
	for _, source := range []string{"", "human", "api", "account-sync", "account-daily", "broker-account", " NEWS "} {
		if resumeSourceAllowedWithoutAdmin(source) {
			t.Fatalf("source %q must require admin", source)
		}
	}
}

func TestIntentHTTPStatus(t *testing.T) {
	cases := map[string]int{
		"filled":   http.StatusOK,
		"rejected": http.StatusUnprocessableEntity,
		"unknown":  http.StatusServiceUnavailable,
	}
	for state, want := range cases {
		if got := intentHTTPStatus(state); got != want {
			t.Fatalf("intentHTTPStatus(%q) = %d, want %d", state, got, want)
		}
	}
}

func TestValidateTradeInputs(t *testing.T) {
	ok := []tradeInput{{
		Symbol: "XAUUSD", Side: "buy", OpenPrice: 1, ClosePrice: 2,
		RMultiple: 1.5, GrossRMultiple: 1.6, OpenedAt: 10, ClosedAt: 20,
	}}
	if err := validateTradeInputs(ok); err != nil {
		t.Fatalf("valid trades rejected: %v", err)
	}
	bad := []tradeInput{
		{Side: "buy", OpenedAt: 10, ClosedAt: 20, RMultiple: math.NaN(), OpenPrice: 1, ClosePrice: 2},
		{Side: "buy", OpenedAt: 10, ClosedAt: 20, RMultiple: 1, GrossRMultiple: math.Inf(1), OpenPrice: 1, ClosePrice: 2},
		{Side: "buy", OpenedAt: 0, ClosedAt: 20, RMultiple: 1, OpenPrice: 1, ClosePrice: 2},
		{Side: "buy", OpenedAt: 20, ClosedAt: 10, RMultiple: 1, OpenPrice: 1, ClosePrice: 2},
		{Side: "hold", OpenedAt: 10, ClosedAt: 20, RMultiple: 1, OpenPrice: 1, ClosePrice: 2},
		{Side: "buy", OpenedAt: 10, ClosedAt: 20, RMultiple: 1, OpenPrice: 0, ClosePrice: 2},
		{Side: "buy", OpenedAt: 10, ClosedAt: 20, RMultiple: 1, OpenPrice: 1, ClosePrice: math.Inf(1)},
	}
	if err := validateTradeInputs([]tradeInput{
		{Side: "buy", OpenedAt: 10, ClosedAt: 30, RMultiple: 1, OpenPrice: 1, ClosePrice: 2},
		{Side: "buy", OpenedAt: 15, ClosedAt: 25, RMultiple: 1, OpenPrice: 1, ClosePrice: 2},
	}); err == nil {
		t.Fatal("out-of-order closed_at trades accepted")
	}
	for i, tr := range bad {
		if err := validateTradeInputs([]tradeInput{tr}); err == nil {
			t.Fatalf("bad trade %d accepted", i)
		}
	}
}

func TestResolveUnknownIntentValidation(t *testing.T) {
	if err := (&gateway.Gateway{}).ResolveUnknownIntent(context.Background(), 1, "   "); err == nil {
		t.Fatal("expected resolution note validation error")
	}
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	h := New(nil, nil, nil, nil)
	cases := []string{
		`{}`,
		`{"confirm_no_fill":true}`,
		`{"confirm_no_fill":false,"note":"x"}`,
	}
	for _, body := range cases {
		req := httptest.NewRequest(http.MethodPost, "/api/intents/1/resolve-unknown", bytes.NewBufferString(body))
		req.Header.Set("X-Admin-Token", "secret-human-token")
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusBadRequest {
			t.Fatalf("body %s: expected 400, got %d (%s)", body, rec.Code, rec.Body.String())
		}
	}
	req := httptest.NewRequest(http.MethodPost, "/api/intents/bad/resolve-unknown", bytes.NewBufferString(`{"confirm_no_fill":true,"note":"x"}`))
	req.Header.Set("X-Admin-Token", "secret-human-token")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("bad id: expected 400, got %d", rec.Code)
	}
	req = httptest.NewRequest(http.MethodPost, "/api/intents/1/resolve-unknown", bytes.NewBufferString(`{"confirm_no_fill":true,"note":"verified no fill"}`))
	req.Header.Set("X-Admin-Token", "secret-human-token")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("resolve-unknown without broker: expected 503 fail closed, got %d (%s)", rec.Code, rec.Body.String())
	}
}
