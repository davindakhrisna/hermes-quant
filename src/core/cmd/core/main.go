// Command core is the control plane: gateway, risk, recorder, account sync, API.
package main

import (
	"context"
	"errors"
	"log"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"hermes-quant/core/internal/account"
	"hermes-quant/core/internal/api"
	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/brokerconfig"
	"hermes-quant/core/internal/canonical"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/history"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/monitor"
	"hermes-quant/core/internal/mt5instances"
	"hermes-quant/core/internal/recorder"
	"hermes-quant/core/internal/store"
)

func main() {
	dsn := os.Getenv("DATABASE_URL")
	if dsn == "" {
		log.Fatal("core: DATABASE_URL is required")
	}
	if strings.TrimSpace(os.Getenv("CORE_ADMIN_TOKEN")) == "" {
		log.Fatal("core: CORE_ADMIN_TOKEN is required")
	}
	port := os.Getenv("PORT")
	if port == "" {
		port = "8080"
	}
	equity, err := strconv.ParseFloat(envOr("ACCOUNT_EQUITY", "10000"), 64)
	if err != nil {
		log.Fatalf("core: ACCOUNT_EQUITY is not a number: %v", err)
	}
	mode := envOr("ACCOUNT_MODE", "hedging")
	killDD, err := strconv.ParseFloat(envOr("KILL_DD_PCT", "20"), 64)
	if err != nil {
		log.Fatalf("core: KILL_DD_PCT is not a number: %v", err)
	}

	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()

	st, err := store.Open(ctx, dsn, envOr("MIGRATIONS_DIR", "./migrations"))
	if err != nil {
		log.Fatalf("core: %v", err)
	}
	defer st.Close()

	var marketClient *market.Client
	var orderBroker broker.Broker
	if envOr("BROKER", "fake") == "http" {
		marketClient = market.New(envOr("BRIDGE_URL", "http://bridge:8090"))
		orderBroker = broker.NewHTTP(marketClient)
		log.Printf("core: broker=http bridge=%s", envOr("BRIDGE_URL", "http://bridge:8090"))
	} else {
		orderBroker = broker.NewFake(20000)
		log.Printf("core: broker=fake")
	}

	gw := gateway.New(st.Pool, orderBroker)
	if marketClient != nil {
		gw.SetSymbolResolver(func(ctx context.Context, q canonical.Querier, instrument, stored string) string {
			if symbol, ok := canonical.ResolveWorkspaceSymbol(ctx, q, marketClient, instrument, stored); ok && symbol != "" {
				return symbol
			}
			if trimmed := strings.TrimSpace(stored); trimmed != "" {
				return trimmed
			}
			return ""
		})
		gw.SetBrokerPositionCounter(func(ctx context.Context) (int, error) {
			positions, err := marketClient.Positions(ctx)
			if err != nil {
				return 0, err
			}
			return len(positions), nil
		})
		gw.SetPositionCosts(func(ctx context.Context, ticket int64, days int) (market.PositionCosts, error) {
			return marketClient.PositionCosts(ctx, ticket, days)
		})
	}
	if err := gw.SeedAccount(ctx, equity, mode); err != nil {
		log.Fatalf("core: %v", err)
	}

	runCtx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	if marketClient != nil {
		defaultOffset, err := strconv.Atoi(envOr("BROKER_TZ_OFFSET_SECONDS", "0"))
		if err != nil {
			log.Fatalf("core: BROKER_TZ_OFFSET_SECONDS is not an integer: %v", err)
		}
		settings, err := brokerconfig.LoadOrSeed(ctx, st.Pool, brokerconfig.Settings{
			TradingMode:     strings.ToUpper(envOr("TRADING_MODE", "NORMAL")),
			TZOffsetSeconds: defaultOffset,
			TZDSTZone:       os.Getenv("BROKER_TZ_DST_ZONE"),
		})
		if err != nil {
			log.Fatalf("core: broker settings: %v", err)
		}
		brokerconfig.Apply(marketClient, settings)
		log.Printf("core: broker settings trading_mode=%s tz_offset=%ds tz_dst_zone=%q",
			settings.TradingMode, settings.TZOffsetSeconds, settings.TZDSTZone)
	}

	var dockerMgr mt5instances.DockerManager
	if mgrURL := strings.TrimSpace(os.Getenv("MT5_MANAGER_URL")); mgrURL != "" {
		dockerMgr = mt5instances.NewHTTPDockerManager(mgrURL, os.Getenv("CORE_ADMIN_TOKEN"))
		log.Printf("core: mt5-manager=%s", mgrURL)
	}
	maxInstances, err := strconv.Atoi(envOr("MAX_MT5_INSTANCES", "5"))
	if err != nil || maxInstances < 1 {
		maxInstances = mt5instances.DefaultMaxInstances
	}
	mt5Svc := mt5instances.NewService(st.Pool, marketClient, dockerMgr, maxInstances)
	gw.SetOnFill(func(_ context.Context, ev gateway.FillEvent) {
		go mt5Svc.FanOutPlace(context.Background(), mt5instances.FanoutOrder{
			IntentID:      ev.IntentID,
			PrimaryTicket: ev.Ticket,
			IdemKey:       ev.IdemKey,
			WorkspaceID:   ev.WorkspaceID,
			Instrument:    ev.Instrument,
			Symbol:        ev.Symbol,
			Side:          ev.Side,
			EntryPrice:    ev.EntryPrice,
			SL:            ev.SL,
			TP:            ev.TP,
		})
	})

	var syncFn func(context.Context) error
	if marketClient != nil {
		go recorder.New(st.Pool, marketClient).Run(runCtx, 60*time.Second)
		sync := account.New(st.Pool, marketClient, killDD)
		sync.SetLateFillReconciler(func(ctx context.Context, pos market.Position) (bool, error) {
			return gw.ReconcileLateFill(ctx, pos, marketClient.Symbol)
		})
		sync.SetCloseRecorder(func(ctx context.Context, ticket string, closePrice float64, reason string, costs market.PositionCosts) error {
			_, err := gw.RecordCloseWithCosts(ctx, ticket, closePrice, reason, costs.Profit, costs.Commission, costs.Swap, true)
			if errors.Is(err, gateway.ErrNotFound) {
				return nil
			}
			return err
		})
		syncFn = func(ctx context.Context) error {
			err := sync.SyncOnce(ctx)
			_ = mt5Svc.SyncOnce(ctx)
			return err
		}
		go sync.Run(runCtx, 30*time.Second)
		go mt5Svc.RunSync(runCtx, 30*time.Second)
		mon := monitor.New(st.Pool, gw, marketClient)
		mon.SetOnFlatten(func(ctx context.Context, ticket string) {
			mt5Svc.FanOutClose(ctx, ticket)
		})
		go mon.Run(runCtx, 10*time.Second)
		go history.Bootstrap(runCtx, st.Pool, marketClient, func(ctx context.Context) error {
			seeded, err := gw.EnsureDefaultPaperSlots(ctx)
			if err != nil {
				return err
			}
			if seeded > 0 {
				log.Printf("core: seeded %d default paper slots", seeded)
			}
			if err := gw.EnsureActiveSlotHistoricalPaper(ctx, time.Now().UTC()); err != nil {
				return err
			}
			return nil
		})
	}
	go gw.RunForwardLifecycle(runCtx, 30*time.Second)

	handler := api.WithCanonicalBackfill(
		api.NewWithMT5(gw, st.Pool, marketClient, syncFn, mt5Svc),
		st.Pool,
		marketClient,
	)
	srv := &http.Server{
		Addr:              ":" + port,
		Handler:           handler,
		ReadHeaderTimeout: 5 * time.Second,
		WriteTimeout:      60 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	go func() {
		<-runCtx.Done()
		shutCtx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if err := srv.Shutdown(shutCtx); err != nil {
			log.Printf("core: graceful shutdown error: %v", err)
		}
	}()
	log.Printf("core listening on :%s", port)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
}

func envOr(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}
