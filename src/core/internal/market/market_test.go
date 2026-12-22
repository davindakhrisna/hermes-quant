package market

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestCloseRejectsNonFillRetcodeAndZeroPrice(t *testing.T) {
	cases := []struct {
		name string
		body string
		ok   bool
	}{
		{"rejected_market_closed", `{"retcode":10018,"price":0.0}`, false},
		{"zero_retcode", `{"retcode":0,"price":100.0}`, false},
		{"zero_price", `{"retcode":10009,"price":0.0}`, false},
		{"done_ok", `{"retcode":10009,"price":43500.5}`, true},
		{"partial_ok", `{"retcode":10010,"price":43500.5}`, true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				_, _ = w.Write([]byte(tc.body))
			}))
			defer srv.Close()

			c := New(srv.URL)
			px, err := c.Close(context.Background(), 42)
			if tc.ok && (err != nil || px != 43500.5) {
				t.Fatalf("expected ok price 43500.5, got px=%v err=%v", px, err)
			}
			if !tc.ok && err == nil {
				t.Fatalf("expected error for %s, got nil (px=%v)", tc.name, px)
			}
		})
	}
}

func TestPositionsPreservesPriceOpen(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"positions":[{"ticket":7,"symbol":"BTCUSDm","type":0,"volume":0.01,"price_open":43500.25,"sl":43000.0,"tp":44500.0,"profit":5.0}]}`))
	}))
	defer srv.Close()

	rows, err := New(srv.URL).Positions(context.Background())
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if len(rows) != 1 || rows[0].PriceOpen != 43500.25 {
		t.Fatalf("expected price_open 43500.25 preserved, got %+v", rows)
	}
}

func TestClientAttachesBrokerRuntimeHeaders(t *testing.T) {
	var gotOffset, gotZone, gotMode string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotOffset = r.Header.Get("X-Broker-TZ-Offset-Seconds")
		gotZone = r.Header.Get("X-Broker-TZ-DST-Zone")
		gotMode = r.Header.Get("X-Trading-Mode")
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"symbol":"XAUUSD","server_time":1700000000}`))
	}))
	defer srv.Close()

	c := New(srv.URL)
	c.SetRuntime(RuntimeConfig{TradingMode: "HERETIC", TZOffsetSeconds: 7200, TZDSTZone: "America/New_York"})
	if _, err := c.BrokerClock(context.Background(), "XAUUSD"); err != nil {
		t.Fatalf("BrokerClock: %v", err)
	}
	if gotOffset != "7200" || gotZone != "America/New_York" || gotMode != "HERETIC" {
		t.Fatalf("headers offset=%q zone=%q mode=%q", gotOffset, gotZone, gotMode)
	}
}
