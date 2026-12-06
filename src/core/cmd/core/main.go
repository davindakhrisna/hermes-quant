// Command core is the control plane: gateway, risk, recorder, account sync, API.
package main

import (
	"context"
	"log"
	"net/http"
	"os"
	"strconv"
	"time"

	"hermes-quant/core/internal/account"
	"hermes-quant/core/internal/api"
	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/monitor"
	"hermes-quant/core/internal/recorder"
	"hermes-quant/core/internal/store"
)

func main() {
	dsn := os.Getenv("DATABASE_URL")
	if dsn == "" {
		log.Fatal("core: DATABASE_URL is required")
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
	if err := gw.SeedAccount(ctx, equity, mode); err != nil {
		log.Fatalf("core: %v", err)
	}

	var syncFn func(context.Context) error
	if marketClient != nil {
		go recorder.New(st.Pool, marketClient).Run(context.Background(), 60*time.Second)
		sync := account.New(st.Pool, marketClient, killDD)
		syncFn = sync.SyncOnce
		go sync.Run(context.Background(), 30*time.Second)
		go monitor.New(st.Pool, gw, marketClient).Run(context.Background(), 20*time.Second)
	}

	srv := &http.Server{
		Addr:              ":" + port,
		Handler:           api.New(gw, st.Pool, marketClient, syncFn),
		ReadHeaderTimeout: 5 * time.Second,
		WriteTimeout:      30 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	log.Printf("core listening on :%s", port)
	log.Fatal(srv.ListenAndServe())
}

func envOr(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}