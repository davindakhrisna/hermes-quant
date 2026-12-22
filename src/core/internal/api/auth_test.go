package api

import (
	"bytes"
	"math"
	"net/http"
	"net/http/httptest"
	"testing"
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
	t.Setenv("CORE_ADMIN_TOKEN", "")
	h := New(nil, nil, nil, nil)

	req := httptest.NewRequest(http.MethodPost, "/api/resume", bytes.NewBufferString(`{bad json`))
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("malformed resume payload: expected 400, got %d (%s)", rec.Code, rec.Body.String())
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
	for i, tr := range bad {
		if err := validateTradeInputs([]tradeInput{tr}); err == nil {
			t.Fatalf("bad trade %d accepted", i)
		}
	}
}
