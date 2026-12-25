package market

import (
	"context"
	"math"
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
		{"partial_ambiguous_rejected", `{"retcode":10010,"price":43500.5}`, false},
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

func TestClientSymbolCarriesSwapAndFillingFields(t *testing.T) {
	cases := []struct {
		name     string
		payload  string
		filling  int
		swapLong float64
		swapSh   float64
	}{
		{"standard account fixture", `{"name":"XAUUSDm","description":"Gold","contract_size":100,"tick_size":0.01,"tick_value":1,"volume_min":0.01,"volume_max":100,"volume_step":0.01,"digits":2,"filling_mode":1,"swap_long":-30.0,"swap_short":-10.0}`, 1, -30, -10},
		{"cent account fixture", `{"name":"USTEC.c","description":"US Tech 100","contract_size":1,"tick_size":0.01,"tick_value":0.01,"volume_min":0.01,"volume_max":100,"volume_step":0.01,"digits":2,"filling_mode":2,"swap_long":-12.5,"swap_short":-5.0}`, 2, -12.5, -5},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/symbol" {
					http.NotFound(w, r)
					return
				}
				w.Header().Set("Content-Type", "application/json")
				_, _ = w.Write([]byte(tc.payload))
			}))
			defer srv.Close()
			info, err := New(srv.URL).Symbol(context.Background(), "any")
			if err != nil {
				t.Fatalf("Symbol: %v", err)
			}
			if info.FillingMode != tc.filling || info.SwapLong != tc.swapLong || info.SwapShort != tc.swapSh {
				t.Fatalf("symbol fields not decoded: %+v", info)
			}
		})
	}
}

func TestClientHTTPErrorContractDistinguishesRejectionFromAmbiguous(t *testing.T) {
	for _, tc := range []struct {
		status   int
		body     string
		rejected bool
		message  string
	}{
		{422, `{"error":"Invalid stops"}`, true, "Invalid stops"},
		{400, `{"error":"Market closed"}`, true, "Market closed"},
		{503, `{"error":"outcome unknown"}`, false, "outcome unknown"},
		{500, `boom`, false, "boom"},
	} {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.WriteHeader(tc.status)
			_, _ = w.Write([]byte(tc.body))
		}))
		_, err := New(srv.URL).Symbol(context.Background(), "XAUUSD")
		srv.Close()
		if err == nil {
			t.Fatalf("status %d: expected error", tc.status)
		}
		he, ok := AsHTTPError(err)
		if !ok || he.StatusCode != tc.status || he.Message != tc.message {
			t.Fatalf("status %d: unexpected HTTPError: %+v ok=%v err=%v", tc.status, he, ok, err)
		}
		if IsRejectedError(err) != tc.rejected {
			t.Fatalf("status %d: IsRejectedError=%v want %v", tc.status, IsRejectedError(err), tc.rejected)
		}
	}
}

func TestAggregatePositionCostsUsesClosingAndEntryDeals(t *testing.T) {
	deals := []Deal{
		{Ticket: 1, Position: 10, Entry: 0, Price: 100, Volume: 1, Commission: -0.5, Swap: -0.1},
		{Ticket: 2, Position: 10, Entry: 1, Price: 105, Volume: 1, Profit: 25, Commission: -0.5, Swap: -0.2},
		{Ticket: 3, Position: 11, Entry: 1, Price: 200, Volume: 1, Profit: 50, Commission: -1, Swap: 0},
	}
	costs := AggregatePositionCosts(deals, 10)
	if !costs.HasExit || costs.Profit != 25 || costs.Commission != -1.0 || math.Abs(costs.Swap-(-0.3)) > 1e-9 || costs.ExitPrice != 105 {
		t.Fatalf("unexpected costs: %+v", costs)
	}
	missing := AggregatePositionCosts(deals, 99)
	if missing.HasExit {
		t.Fatalf("missing position reported exit: %+v", missing)
	}
}

func TestRetcodeDefinitelyRejectedIncludesHedgeProhibited(t *testing.T) {
	if !RetcodeDefinitelyRejected(10046) {
		t.Fatal("10046 hedge prohibited must be a definite rejection")
	}
	if RetcodeDefinitelyRejected(10012) || RetcodeDefinitelyRejected(10011) || RetcodeDefinitelyRejected(10031) {
		t.Fatal("timeout/error/connection retcodes must remain ambiguous")
	}
}

func TestClientForTargetSendsInstanceHeaders(t *testing.T) {
	var gotHost, gotPort, gotGUIPort, gotMode string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotHost = r.Header.Get("X-MT5-Host")
		gotPort = r.Header.Get("X-MT5-Port")
		gotGUIPort = r.Header.Get("X-MT5-GUI-Port")
		gotMode = r.Header.Get("X-Trading-Mode")
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"status":"ok"}`))
	}))
	defer srv.Close()

	base := New(srv.URL)
	targeted := base.ForTarget(Target{Host: "hermes-quant-mt5-acc2", RPyCPort: 8001, GUIPort: 8091}, RuntimeConfig{TradingMode: "HERETIC"})
	if err := targeted.Health(context.Background()); err != nil {
		t.Fatalf("Health: %v", err)
	}
	if gotHost != "hermes-quant-mt5-acc2" || gotPort != "8001" || gotGUIPort != "8091" || gotMode != "HERETIC" {
		t.Fatalf("unexpected target headers: host=%q port=%q gui=%q mode=%q", gotHost, gotPort, gotGUIPort, gotMode)
	}
}
