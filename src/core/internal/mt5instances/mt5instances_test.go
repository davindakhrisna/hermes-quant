package mt5instances

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"

	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/testpg"
)

func TestValidateSlug(t *testing.T) {
	for _, ok := range []string{"ftmo-100k", "acc2", "exness-cent", "a1"} {
		got, err := ValidateSlug(ok)
		if err != nil || got != ok {
			t.Fatalf("ValidateSlug(%q) = (%q, %v), want (%q, nil)", ok, got, err, ok)
		}
	}
	for _, bad := range []string{"", "primary", "mt5", "default", "all", "a", "-lead", "trail-", "bad--dash", "has space", "../evil", "very-long-slug-exceeding-limit-24"} {
		if _, err := ValidateSlug(bad); err == nil {
			t.Fatalf("ValidateSlug(%q) succeeded, expected error", bad)
		}
	}
}

func TestAdaptLevelsPreservesRiskRewardAcrossBrokers(t *testing.T) {
	sl, tp, err := adaptLevels("buy", 20000.0, 19950.0, 20100.0, 20015.25, 0.01, 2)
	if err != nil {
		t.Fatalf("adaptLevels buy: %v", err)
	}
	if sl != 19965.25 || tp != 20115.25 {
		t.Fatalf("buy adapted levels = (%v, %v), want (19965.25, 20115.25)", sl, tp)
	}

	sl, tp, err = adaptLevels("sell", 20000.0, 20050.0, 19900.0, 19990.5, 0.01, 2)
	if err != nil {
		t.Fatalf("adaptLevels sell: %v", err)
	}
	if sl != 20040.5 || tp != 19890.5 {
		t.Fatalf("sell adapted levels = (%v, %v), want (20040.5, 19890.5)", sl, tp)
	}
}

func TestCheckInstanceDrawdown(t *testing.T) {
	inst := Instance{PeakEquity: 10000, DayStartEquity: 10000}
	if msg := checkInstanceDrawdown(inst, 9800, 3, 20); msg != "" {
		t.Fatalf("unexpected drawdown trip at 2%%: %s", msg)
	}
	if msg := checkInstanceDrawdown(inst, 9650, 3, 20); msg == "" {
		t.Fatal("expected daily drawdown trip at 3.5%")
	}
	if msg := checkInstanceDrawdown(inst, 7900, 3, 20); msg == "" {
		t.Fatal("expected kill drawdown trip at 21%")
	}
}

func TestResolveInstanceSymbolStandardAndCentFixtures(t *testing.T) {
	cases := []struct {
		name    string
		catalog string
		wantSym string
		symJSON string
		tickVal float64
		volMin  float64
	}{
		{
			name:    "standard account NDX100",
			catalog: `{"symbols":[{"name":"NDX100","description":"US Tech 100 Index"}]}`,
			wantSym: "NDX100",
			symJSON: `{"name":"NDX100","description":"US Tech 100 Index","contract_size":1,"tick_size":0.01,"tick_value":0.01,"volume_min":0.1,"volume_max":100,"volume_step":0.1,"digits":2}`,
			tickVal: 0.01,
			volMin:  0.1,
		},
		{
			name:    "cent account USTEC.c",
			catalog: `{"symbols":[{"name":"USTEC.c","description":"US Tech 100 Cent"}]}`,
			wantSym: "USTEC.c",
			symJSON: `{"name":"USTEC.c","description":"US Tech 100 Cent","contract_size":1,"tick_size":0.01,"tick_value":0.0001,"volume_min":0.01,"volume_max":100,"volume_step":0.01,"digits":2}`,
			tickVal: 0.0001,
			volMin:  0.01,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				switch r.URL.Path {
				case "/symbols":
					_, _ = w.Write([]byte(tc.catalog))
				case "/symbol":
					if r.URL.Query().Get("name") == tc.wantSym {
						_, _ = w.Write([]byte(tc.symJSON))
						return
					}
					w.WriteHeader(http.StatusNotFound)
					_, _ = w.Write([]byte(`{"error":"not found"}`))
				default:
					http.NotFound(w, r)
				}
			}))
			defer srv.Close()

			sym, info, err := resolveInstanceSymbol(context.Background(), market.New(srv.URL), "USTEC", "US100.cash")
			if err != nil {
				t.Fatalf("resolveInstanceSymbol: %v", err)
			}
			if sym != tc.wantSym || info.TickValue != tc.tickVal || info.VolumeMin != tc.volMin {
				t.Fatalf("got sym=%q info=%+v, want %q", sym, info, tc.wantSym)
			}
		})
	}
}

type fakeDockerMgr struct {
	mu        sync.Mutex
	created   map[string]ContainerStatus
	failNext  error
	restarted []string
	deleted   []string
}

func newFakeDockerMgr() *fakeDockerMgr {
	return &fakeDockerMgr{
		created: map[string]ContainerStatus{
			PrimarySlug: {Slug: PrimarySlug, ContainerName: PrimaryContainerName, State: "running", Running: true, Health: "healthy"},
		},
	}
}

func (f *fakeDockerMgr) Create(_ context.Context, slug string) (ContainerStatus, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.failNext != nil {
		err := f.failNext
		f.failNext = nil
		return ContainerStatus{}, err
	}
	st := ContainerStatus{
		Slug:          slug,
		ContainerID:   "cid-" + slug,
		ContainerName: ContainerNameForSlug(slug),
		State:         "running",
		Health:        "starting",
		Running:       true,
		VolumeName:    VolumeNameForSlug(slug),
	}
	f.created[slug] = st
	return st, nil
}

func (f *fakeDockerMgr) Delete(_ context.Context, slug string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if slug == PrimarySlug {
		return ErrCannotDeletePrimary
	}
	delete(f.created, slug)
	f.deleted = append(f.deleted, slug)
	return nil
}

func (f *fakeDockerMgr) Restart(_ context.Context, slug string) (ContainerStatus, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.restarted = append(f.restarted, slug)
	st := f.created[slug]
	st.Running = true
	st.State = "running"
	return st, nil
}

func (f *fakeDockerMgr) List(_ context.Context) ([]ContainerStatus, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := make([]ContainerStatus, 0, len(f.created))
	for _, st := range f.created {
		out = append(out, st)
	}
	return out, nil
}

func TestServiceCRUDPrimaryLockAndIsolatedFanOut(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()

	var mu sync.Mutex
	ordersByHost := make(map[string]int)
	closedByHost := make(map[string][]int64)
	modifiedByHost := make(map[string][]int64)

	bridgeSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		host := r.Header.Get("X-MT5-Host")
		w.Header().Set("Content-Type", "application/json")
		if host == "hermes-quant-mt5-broken" {
			w.WriteHeader(http.StatusServiceUnavailable)
			_, _ = w.Write([]byte(`{"error":"mt5 offline"}`))
			return
		}
		switch r.URL.Path {
		case "/account":
			_, _ = w.Write([]byte(`{"login":55001,"server":"Exness-Cent","currency":"USC","balance":50000,"equity":50000,"margin":0,"margin_free":50000,"leverage":500}`))
		case "/symbols":
			_, _ = w.Write([]byte(`{"symbols":[{"name":"USTEC.c","description":"US Tech 100 Cent"}]}`))
		case "/symbol":
			if r.URL.Query().Get("name") == "USTEC.c" {
				_, _ = w.Write([]byte(`{"name":"USTEC.c","description":"US Tech 100 Cent","contract_size":1,"tick_size":0.01,"tick_value":0.01,"volume_min":0.01,"volume_max":100,"volume_step":0.01,"digits":2}`))
				return
			}
			w.WriteHeader(http.StatusNotFound)
			_, _ = w.Write([]byte(`{"error":"not found"}`))
		case "/tick":
			_, _ = w.Write([]byte(`{"symbol":"USTEC.c","bid":20005.0,"ask":20006.0,"time":1700000000}`))
		case "/order":
			mu.Lock()
			ordersByHost[host]++
			mu.Unlock()
			_, _ = w.Write([]byte(`{"retcode":10009,"ticket":7701,"price":20006.0,"comment":"done"}`))
		case "/modify":
			var body struct {
				Ticket int64 `json:"ticket"`
			}
			_ = json.NewDecoder(r.Body).Decode(&body)
			mu.Lock()
			modifiedByHost[host] = append(modifiedByHost[host], body.Ticket)
			mu.Unlock()
			_, _ = w.Write([]byte(`{"retcode":10009,"comment":"modified"}`))
		case "/close":
			var body struct {
				Ticket int64 `json:"ticket"`
			}
			_ = json.NewDecoder(r.Body).Decode(&body)
			mu.Lock()
			closedByHost[host] = append(closedByHost[host], body.Ticket)
			mu.Unlock()
			_, _ = w.Write([]byte(`{"retcode":10009,"price":20040.0}`))
		case "/deals":
			_, _ = w.Write([]byte(`{"deals":[{"ticket":99,"position":7701,"entry":1,"price":20040.0,"volume":0.5,"profit":170.0,"commission":-1.0,"swap":0}]}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer bridgeSrv.Close()

	dockerMgr := newFakeDockerMgr()
	svc := NewService(st.Pool, market.New(bridgeSrv.URL), dockerMgr, 4)

	// 1. Primary exists and cannot be deleted via Service OR raw SQL.
	if err := svc.Delete(ctx, PrimarySlug, true); !errors.Is(err, ErrCannotDeletePrimary) {
		t.Fatalf("Delete(primary) = %v, want ErrCannotDeletePrimary", err)
	}
	if _, err := st.Pool.Exec(ctx, "DELETE FROM mt5_instances WHERE is_primary = TRUE"); err == nil {
		t.Fatal("raw SQL DELETE of primary MT5 instance succeeded, expected trigger error")
	}

	// 2. Rollback DB row when Docker container creation fails.
	dockerMgr.failNext = errors.New("docker daemon error")
	if _, err := svc.Create(ctx, CreateRequest{Slug: "temp-fail", Name: "Temp Fail"}); err == nil {
		t.Fatal("expected create error when docker fails")
	}
	if _, err := svc.GetBySlug(ctx, "temp-fail"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected rolled-back DB row, got err=%v", err)
	}

	// 3. Create two secondary instances: one healthy cent account, one offline/broken.
	if _, err := svc.Create(ctx, CreateRequest{Slug: "cent-acc", Name: "Exness Cent", TradingMode: "NORMAL"}); err != nil {
		t.Fatalf("Create cent-acc: %v", err)
	}
	if _, err := svc.Create(ctx, CreateRequest{Slug: "broken", Name: "Offline Broker", TradingMode: "NORMAL"}); err != nil {
		t.Fatalf("Create broken: %v", err)
	}

	// 4. Fan-out place: healthy cent account fills, broken account fails isolated without blocking.
	order := FanoutOrder{
		PrimaryTicket: "1001",
		IdemKey:       "idem-1001",
		Instrument:    "USTEC",
		Symbol:        "US100.cash",
		Side:          "buy",
		EntryPrice:    20000.0,
		SL:            19950.0,
		TP:            20100.0,
	}
	results := svc.FanOutPlace(ctx, order)
	if len(results) != 2 {
		t.Fatalf("expected 2 fan-out results, got %+v", results)
	}
	if results[0].State != "open" || results[0].Symbol != "USTEC.c" || results[0].Ticket != "7701" {
		t.Fatalf("expected cent-acc to open USTEC.c ticket 7701, got %+v", results[0])
	}
	if results[1].State != "failed" {
		t.Fatalf("expected broken account to fail isolated, got %+v", results[1])
	}

	// 5. Idempotency: re-running FanOutPlace with the same idem_key must NEVER place twice.
	dupResults := svc.FanOutPlace(ctx, order)
	for _, r := range dupResults {
		if r.State != "duplicate" {
			t.Fatalf("expected duplicate on replay, got %+v", r)
		}
	}
	if ordersByHost["hermes-quant-mt5-cent-acc"] != 1 {
		t.Fatalf("expected exactly 1 order placed on cent-acc, got %d", ordersByHost["hermes-quant-mt5-cent-acc"])
	}

	// 6. Fan-out modify & close linked to primary ticket 1001.
	svc.FanOutModify(ctx, "1001", 20000.0, 19980.0, 20120.0)
	if len(modifiedByHost["hermes-quant-mt5-cent-acc"]) != 1 {
		t.Fatalf("expected modify fan-out on cent-acc, got %+v", modifiedByHost)
	}

	// Refuses non-forced delete while open position exists.
	if err := svc.Delete(ctx, "cent-acc", false); !errors.Is(err, ErrOpenPositions) {
		t.Fatalf("expected ErrOpenPositions on non-forced delete, got %v", err)
	}

	svc.FanOutClose(ctx, "1001")
	if len(closedByHost["hermes-quant-mt5-cent-acc"]) != 1 {
		t.Fatalf("expected close fan-out on cent-acc, got %+v", closedByHost)
	}

	// 7. Permanent delete removes both Docker container and DB row.
	if err := svc.Delete(ctx, "cent-acc", false); err != nil {
		t.Fatalf("Delete cent-acc after close: %v", err)
	}
	if _, err := svc.GetBySlug(ctx, "cent-acc"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected cent-acc deleted from DB, got %v", err)
	}
	if len(dockerMgr.deleted) != 1 || dockerMgr.deleted[0] != "cent-acc" {
		t.Fatalf("expected dockerMgr.Delete(cent-acc), got %+v", dockerMgr.deleted)
	}
}

func TestSyncOnceBrokerSwitchIsolationPositionReconcileAndCloseAll(t *testing.T) {
	st := testpg.Open(t)
	ctx := context.Background()

	var mu sync.Mutex
	acc2Login := int64(20001)
	acc2Equity := 10000.0
	acc2PositionsOpen := true
	closeAllHits := 0

	bridgeSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		host := r.Header.Get("X-MT5-Host")
		w.Header().Set("Content-Type", "application/json")
		mu.Lock()
		login := acc2Login
		eq := acc2Equity
		open := acc2PositionsOpen
		mu.Unlock()

		if host == "hermes-quant-mt5-acc-offline" {
			w.WriteHeader(http.StatusServiceUnavailable)
			_, _ = w.Write([]byte(`{"error":"connection refused"}`))
			return
		}
		switch r.URL.Path {
		case "/account":
			_, _ = w.Write([]byte(`{"login":` + jsonInt(login) + `,"server":"Demo-Srv","currency":"USD","balance":` + jsonFloat(eq) + `,"equity":` + jsonFloat(eq) + `,"margin":0,"margin_free":` + jsonFloat(eq) + `,"leverage":100}`))
		case "/positions":
			if open {
				_, _ = w.Write([]byte(`{"positions":[{"ticket":8801,"symbol":"NDX100","type":0,"volume":0.1,"price_open":20000,"sl":19950,"tp":20100,"profit":50}]}`))
			} else {
				_, _ = w.Write([]byte(`{"positions":[]}`))
			}
		case "/deals":
			_, _ = w.Write([]byte(`{"deals":[{"ticket":990,"position":8801,"entry":1,"price":20100.0,"volume":0.1,"profit":100.0,"commission":-0.5,"swap":0}]}`))
		case "/close":
			mu.Lock()
			closeAllHits++
			acc2PositionsOpen = false
			mu.Unlock()
			_, _ = w.Write([]byte(`{"retcode":10009,"price":20050.0}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer bridgeSrv.Close()

	dockerMgr := newFakeDockerMgr()
	svc := NewService(st.Pool, market.New(bridgeSrv.URL), dockerMgr, 4)

	acc2, err := svc.Create(ctx, CreateRequest{Slug: "acc-two", Name: "Account Two"})
	if err != nil {
		t.Fatalf("Create acc-two: %v", err)
	}
	if _, err := svc.Create(ctx, CreateRequest{Slug: "acc-offline", Name: "Offline Account"}); err != nil {
		t.Fatalf("Create acc-offline: %v", err)
	}

	// Seed an open secondary execution on acc-two.
	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO mt5_instance_executions (instance_id, primary_ticket, idem_key, instrument, symbol, side, volume, ticket, open_price, sl, tp, state)
		VALUES ($1, '500', 'idem-500', 'USTEC', 'NDX100', 'buy', 0.1, '8801', 20000, 19950, 20100, 'open')`, acc2.ID); err != nil {
		t.Fatalf("seed execution: %v", err)
	}

	// First sync binds login 20001@Demo-Srv and records offline error on acc-offline without halting acc-two.
	if err := svc.SyncOnce(ctx); err != nil {
		t.Fatalf("SyncOnce 1: %v", err)
	}
	got2, _ := svc.GetBySlug(ctx, "acc-two")
	if got2.Halted || got2.BrokerLogin == nil || *got2.BrokerLogin != 20001 {
		t.Fatalf("expected acc-two bound to 20001 and active, got %+v", got2)
	}
	gotOff, _ := svc.GetBySlug(ctx, "acc-offline")
	if gotOff.LastError == "" {
		t.Fatal("expected last_error recorded on acc-offline")
	}

	// Simulate SL/TP hit: ticket 8801 disappears from broker positions -> reconciled to closed with profit 99.5.
	mu.Lock()
	acc2PositionsOpen = false
	mu.Unlock()
	if err := svc.SyncOnce(ctx); err != nil {
		t.Fatalf("SyncOnce 2: %v", err)
	}
	execs, err := svc.ListExecutions(ctx, 10)
	if err != nil || len(execs) != 1 || execs[0].State != "closed" || execs[0].Profit == nil || *execs[0].Profit != 99.5 {
		t.Fatalf("expected reconciled closed execution with net profit 99.5, got %+v err=%v", execs, err)
	}

	// Simulate broker login switch on acc-two -> isolates halt to acc-two only.
	mu.Lock()
	acc2Login = 99999
	mu.Unlock()
	if err := svc.SyncOnce(ctx); err != nil {
		t.Fatalf("SyncOnce 3: %v", err)
	}
	got2, _ = svc.GetBySlug(ctx, "acc-two")
	if !got2.Halted || got2.HaltReason == "" {
		t.Fatalf("expected acc-two halted after broker switch, got %+v", got2)
	}
	primary, _ := svc.GetBySlug(ctx, PrimarySlug)
	if primary.Halted {
		t.Fatal("primary must NOT be halted by secondary broker switch")
	}

	// FanOutCloseAll closes reachable secondary positions while reporting offline secondary error cleanly.
	mu.Lock()
	acc2PositionsOpen = true
	mu.Unlock()
	errs := svc.FanOutCloseAll(ctx)
	if closeAllHits != 1 {
		t.Fatalf("expected 1 close-all hit on acc-two, got %d", closeAllHits)
	}
	if _, hasOffErr := errs["acc-offline"]; !hasOffErr {
		t.Fatalf("expected error reported for acc-offline, got %+v", errs)
	}
}

func TestSyncPrimaryMetadataPreservesMarginFreeLeverageAndHaltReason(t *testing.T) {
	st := testpg.Open(t)
	testpg.Reset(t, st)
	ctx := context.Background()

	bridgeSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/account":
			_, _ = w.Write([]byte(`{"login":414693805,"server":"Exness-MT5Trial6","currency":"USD","balance":5000,"equity":5000,"margin":0,"margin_free":5000,"leverage":2000}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer bridgeSrv.Close()

	if _, err := st.Pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity, balance, initial_equity,
			day_start_equity, day_start_at, week_start_equity, week_start_at, peak_equity,
			day_pnl, halted, broker_login, broker_server)
		VALUES (1, 'exness', 'hedging', 'USD', 5000, 5000, 5000, 5000, now(),
			5000, now(), 5000, 0, true, 414693805, 'Exness-MT5Trial6')`); err != nil {
		t.Fatal(err)
	}
	const reason = "broker account changed unbound -> 414693805@Exness-MT5Trial6; baselines reset and live trading locked"
	if _, err := st.Pool.Exec(ctx, `INSERT INTO halts (reason, source) VALUES ($1, 'broker-account')`, reason); err != nil {
		t.Fatal(err)
	}

	svc := NewService(st.Pool, market.New(bridgeSrv.URL), nil, 4)
	if err := svc.SyncOnce(ctx); err != nil {
		t.Fatalf("SyncOnce: %v", err)
	}
	primary, err := svc.GetBySlug(ctx, PrimarySlug)
	if err != nil {
		t.Fatal(err)
	}
	if primary.MarginFree != 5000 || primary.Leverage != 2000 {
		t.Fatalf("primary margin_free=%v leverage=%v, want 5000/2000", primary.MarginFree, primary.Leverage)
	}
	if !primary.Halted || primary.HaltReason != reason {
		t.Fatalf("primary halted=%v halt_reason=%q, want true/%q", primary.Halted, primary.HaltReason, reason)
	}

	if _, err := st.Pool.Exec(ctx, `UPDATE accounts SET halted = false WHERE id = 1`); err != nil {
		t.Fatal(err)
	}
	if _, err := st.Pool.Exec(ctx, `UPDATE halts SET cleared_at = now() WHERE cleared_at IS NULL`); err != nil {
		t.Fatal(err)
	}
	if err := svc.SyncOnce(ctx); err != nil {
		t.Fatalf("SyncOnce after resume: %v", err)
	}
	primary, err = svc.GetBySlug(ctx, PrimarySlug)
	if err != nil {
		t.Fatal(err)
	}
	if primary.Halted || primary.HaltReason != "" {
		t.Fatalf("primary halted=%v halt_reason=%q, want false/empty after resume", primary.Halted, primary.HaltReason)
	}
	if primary.MarginFree != 5000 || primary.Leverage != 2000 {
		t.Fatalf("primary margin_free=%v leverage=%v after resume, want 5000/2000", primary.MarginFree, primary.Leverage)
	}
}

func jsonInt(v int64) string {
	b, _ := json.Marshal(v)
	return string(b)
}

func jsonFloat(v float64) string {
	b, _ := json.Marshal(v)
	return string(b)
}
