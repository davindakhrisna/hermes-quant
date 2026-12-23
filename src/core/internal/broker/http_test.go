package broker

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"

	"hermes-quant/core/internal/market"
)

func TestHTTPPlaceRejectsZeroRetcodeAndAcceptsDoneOrPartial(t *testing.T) {
	cases := []struct {
		name string
		body string
		ok   bool
	}{
		{"retcode_zero_rejected", `{"retcode":0,"ticket":0,"price":0}`, false},
		{"retcode_10018_rejected", `{"retcode":10018,"ticket":0,"price":0}`, false},
		{"zero_price_rejected", `{"retcode":10009,"ticket":12,"price":0}`, false},
		{"done_accepted", `{"retcode":10009,"ticket":12,"price":43500.0}`, true},
		{"partial_ambiguous_rejected", `{"retcode":10010,"ticket":13,"price":43501.0}`, false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				_, _ = w.Write([]byte(tc.body))
			}))
			defer srv.Close()

			h := NewHTTP(market.New(srv.URL))
			fill, err := h.Place(context.Background(), Order{Symbol: "BTCUSDm", Side: "buy", Volume: 0.01})
			if tc.ok && (err != nil || fill.Ticket == "" || fill.Price <= 0) {
				t.Fatalf("expected fill, got fill=%+v err=%v", fill, err)
			}
			if !tc.ok && err == nil {
				t.Fatalf("expected error for %s, got fill=%+v", tc.name, fill)
			}
		})
	}
}

func TestHTTPPlaceConsumesStructuredRejectionContract(t *testing.T) {
	cases := []struct {
		name     string
		status   int
		body     string
		rejected bool
	}{
		{"4xx_definite_rejection", 422, `{"error":"Trade disabled"}`, true},
		{"503_ambiguous_after_submit", 503, `{"error":"timeout after submit"}`, false},
		{"500_ambiguous", 500, `{"error":"internal bridge error"}`, false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.WriteHeader(tc.status)
				_, _ = w.Write([]byte(tc.body))
			}))
			defer srv.Close()
			_, err := NewHTTP(market.New(srv.URL)).Place(context.Background(), Order{Symbol: "XAUUSDm", Side: "buy", Volume: 0.01})
			if err == nil {
				t.Fatal("expected error")
			}
			if IsRejection(err) != tc.rejected {
				t.Fatalf("IsRejection(%v) = %v, want %v", err, IsRejection(err), tc.rejected)
			}
		})
	}
}

func TestHTTPCloseConsumesStructuredRejectionContract(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(409)
		_, _ = w.Write([]byte(`{"error":"position already closed"}`))
	}))
	defer srv.Close()
	_, err := NewHTTP(market.New(srv.URL)).Close(context.Background(), "42")
	if !IsRejection(err) {
		t.Fatalf("expected rejection, got %v", err)
	}
}
