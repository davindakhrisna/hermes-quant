package api

import (
	"bytes"
	"context"
	"net/http"
	"net/http/httptest"
	"testing"

	"hermes-quant/core/internal/market"
)

func TestFlattenAllPositionsFailsClosedWhenBrokerUnavailable(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/positions" {
			w.WriteHeader(http.StatusServiceUnavailable)
			_, _ = w.Write([]byte(`{"error":"bridge down"}`))
			return
		}
		http.NotFound(w, r)
	}))
	defer srv.Close()
	s := &Server{market: market.New(srv.URL)}
	closed, errs := s.flattenAllPositions(context.Background(), "test")
	if closed != 0 || len(errs) == 0 {
		t.Fatalf("flatten with bridge error = closed %d errs %v, want fail-closed error", closed, errs)
	}
}

func TestResolveUnknownIntentRequiresFlatVerifiedBroker(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	cases := []struct {
		name       string
		status     int
		body       string
		wantStatus int
	}{
		{"bridge unavailable", http.StatusServiceUnavailable, `{"error":"down"}`, http.StatusServiceUnavailable},
		{"broker has open position", http.StatusOK, `{"positions":[{"ticket":42,"symbol":"XAUUSDm","type":0,"volume":0.01}]}`, http.StatusConflict},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/positions" {
					w.WriteHeader(tc.status)
					_, _ = w.Write([]byte(tc.body))
					return
				}
				http.NotFound(w, r)
			}))
			defer srv.Close()
			h := New(nil, nil, market.New(srv.URL), nil)
			req := httptest.NewRequest(http.MethodPost, "/api/intents/1/resolve-unknown",
				bytes.NewBufferString(`{"confirm_no_fill":true,"note":"verified broker flat"}`))
			req.Header.Set("X-Admin-Token", "secret-human-token")
			rec := httptest.NewRecorder()
			h.ServeHTTP(rec, req)
			if rec.Code != tc.wantStatus {
				t.Fatalf("expected %d, got %d (%s)", tc.wantStatus, rec.Code, rec.Body.String())
			}
		})
	}
}

func TestActivateFailsClosedOnBrokerOpenPositionsOrBridgeError(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	cases := []struct {
		name       string
		status     int
		body       string
		wantStatus int
	}{
		{"bridge unavailable", http.StatusServiceUnavailable, `{"error":"down"}`, http.StatusServiceUnavailable},
		{"broker still has position", http.StatusOK, `{"positions":[{"ticket":42,"symbol":"XAUUSDm","type":0,"volume":0.01}]}`, http.StatusConflict},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/positions" {
					w.WriteHeader(tc.status)
					_, _ = w.Write([]byte(tc.body))
					return
				}
				http.NotFound(w, r)
			}))
			defer srv.Close()
			h := New(nil, nil, market.New(srv.URL), nil)
			req := httptest.NewRequest(http.MethodPost, "/api/workspaces/2/activate", bytes.NewBufferString(`{}`))
			req.Header.Set("X-Admin-Token", "secret-human-token")
			rec := httptest.NewRecorder()
			h.ServeHTTP(rec, req)
			if rec.Code != tc.wantStatus {
				t.Fatalf("expected %d, got %d (%s)", tc.wantStatus, rec.Code, rec.Body.String())
			}
		})
	}
}

func TestThresholdsFromRawProfileUsesGateDefaults(t *testing.T) {
	th := thresholdsFromRawProfile([]byte(`{}`))
	if th.TargetTrades != 200 || th.MinExpectancy != 0.15 || th.MinProfitFactor != 1.3 {
		t.Fatalf("missing snapshot fields fell back to zero thresholds: %+v", th)
	}
}
