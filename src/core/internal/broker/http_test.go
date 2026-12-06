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
		{"partial_accepted", `{"retcode":10010,"ticket":13,"price":43501.0}`, true},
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
