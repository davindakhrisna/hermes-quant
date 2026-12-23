package api

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"

	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
)

func TestStatusForMapsGatewayValidationToBadRequest(t *testing.T) {
	cases := []struct {
		name string
		err  error
		want int
	}{
		{"invalid request", gateway.ErrInvalidRequest, http.StatusBadRequest},
		{"wrapped invalid request", fmt.Errorf("gateway: %w: missing field", gateway.ErrInvalidRequest), http.StatusBadRequest},
		{"invalid config", gateway.ErrInvalidConfig, http.StatusBadRequest},
		{"internal failure", errors.New("database unreachable"), http.StatusServiceUnavailable},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := statusFor(tc.err); got != tc.want {
				t.Fatalf("statusFor(%v) = %d, want %d", tc.err, got, tc.want)
			}
		})
	}
}

func TestGatewayClientValidationUsesInvalidRequest(t *testing.T) {
	ctx := context.Background()
	gw := &gateway.Gateway{}
	if _, err := gw.PlaceIntent(ctx, gateway.IntentRequest{}); !errors.Is(err, gateway.ErrInvalidRequest) {
		t.Fatalf("PlaceIntent validation error = %v, want ErrInvalidRequest", err)
	}
	if _, err := gw.PlaceIntent(ctx, gateway.IntentRequest{IdemKey: "k", Symbol: "XAUUSD", Side: "buy"}); !errors.Is(err, gateway.ErrInvalidRequest) {
		t.Fatalf("PlaceIntent volume validation error = %v, want ErrInvalidRequest", err)
	}
	if errors.Is(gw.ResolveUnknownIntent(ctx, 1, "  "), nil) || !errors.Is(gw.ResolveUnknownIntent(ctx, 1, " "), gateway.ErrInvalidRequest) {
		t.Fatal("ResolveUnknownIntent blank note must return ErrInvalidRequest")
	}
	if _, err := gw.UpdateTradeWindow(ctx, 1, "", ""); !errors.Is(err, gateway.ErrInvalidRequest) {
		t.Fatalf("UpdateTradeWindow validation error = %v, want ErrInvalidRequest", err)
	}
}

func TestBrokerRequestStatusDistinguishesClientRejection(t *testing.T) {
	if got := brokerRequestStatus(fmt.Errorf("probe: %w", &market.HTTPError{StatusCode: http.StatusBadRequest})); got != http.StatusBadRequest {
		t.Fatalf("4xx broker status mapped to %d, want 400", got)
	}
	if got := brokerRequestStatus(&market.HTTPError{StatusCode: http.StatusServiceUnavailable}); got != http.StatusServiceUnavailable {
		t.Fatalf("5xx broker status mapped to %d, want 503", got)
	}
}

func TestIntentRejectsEmptySymbolBeforeBrokerLookup(t *testing.T) {
	h := New(nil, nil, nil, nil)
	req := httptest.NewRequest(http.MethodPost, "/api/intents", bytes.NewBufferString(`{"workspace_id":1,"idem_key":"k","symbol":"","side":"buy","volume":1,"risk_pct":1,"sl":1}`))
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("empty symbol intent status = %d, want 400 (%s)", rec.Code, rec.Body.String())
	}
}
