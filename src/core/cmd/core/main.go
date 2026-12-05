// Command core is the control plane: gateway, risk, scheduler, recorder, API.
package main

import (
	"context"
	"log"
	"net/http"
	"os"
	"strconv"
	"time"

	"hermes-quant/core/internal/api"
	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/gateway"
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

	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()

	st, err := store.Open(ctx, dsn)
	if err != nil {
		log.Fatalf("core: %v", err)
	}
	defer st.Close()

	gw := gateway.New(st.Pool, broker.NewFake(20000))
	if err := gw.SeedAccount(ctx, equity, mode); err != nil {
		log.Fatalf("core: %v", err)
	}

	srv := &http.Server{
		Addr:              ":" + port,
		Handler:           api.New(gw),
		ReadHeaderTimeout: 5 * time.Second,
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
