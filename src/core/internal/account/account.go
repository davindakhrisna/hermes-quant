// Package account keeps the account row in sync with the broker and enforces
// the hard-kill drawdown breaker.
package account

import (
	"context"
	"errors"
	"log"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/market"
)

type Syncer struct {
	pool   *pgxpool.Pool
	client *market.Client
	killDD float64
}

func New(pool *pgxpool.Pool, client *market.Client, killDD float64) *Syncer {
	return &Syncer{pool: pool, client: client, killDD: killDD}
}

func (s *Syncer) Run(ctx context.Context, interval time.Duration) {
	if err := s.SyncOnce(ctx); err != nil {
		log.Printf("account: %v", err)
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if err := s.SyncOnce(ctx); err != nil {
				log.Printf("account: %v", err)
			}
		}
	}
}

// SyncOnce mirrors broker equity into Postgres and trips the kill switch when
// the day drawdown crosses the configured limit. It is idempotent.
func (s *Syncer) SyncOnce(ctx context.Context) error {
	acc, err := s.client.Account(ctx)
	if err != nil {
		return err
	}
	now := time.Now().UTC()

	var halted bool
	var dayStart float64
	var dayAt *time.Time
	if err := s.pool.QueryRow(ctx, `SELECT halted, day_start_equity, day_start_at FROM accounts WHERE id = 1`).
		Scan(&halted, &dayStart, &dayAt); err != nil {
		return err
	}

	if dayAt == nil || dayAt.UTC().YearDay() != now.YearDay() {
		dayStart = acc.Equity
		if _, err := s.pool.Exec(ctx, "UPDATE accounts SET day_start_equity = $1, day_start_at = $2 WHERE id = 1", dayStart, now); err != nil {
			return err
		}
	}
	if _, err := s.pool.Exec(ctx, "UPDATE accounts SET equity = $1, balance = $2 WHERE id = 1", acc.Equity, acc.Balance); err != nil {
		return err
	}

	if !halted && dayStart > 0 && s.killDD > 0 {
		drawdown := (dayStart - acc.Equity) / dayStart * 100
		if drawdown >= s.killDD {
			log.Printf("account: kill switch, drawdown %.2f%% >= %.2f%%", drawdown, s.killDD)
			if err := HaltNow(ctx, s.pool, "drawdown kill", "account-sync"); err != nil {
				return err
			}
			return CloseAll(ctx, s.client)
		}
	}
	if halted {
		return CloseAll(ctx, s.client)
	}
	return nil
}

// HaltNow marks the account halted and records why. Repeated calls are safe.
func HaltNow(ctx context.Context, pool *pgxpool.Pool, reason, source string) error {
	if _, err := pool.Exec(ctx, "UPDATE accounts SET halted = true WHERE id = 1 AND halted = false"); err != nil {
		return err
	}
	if _, err := pool.Exec(ctx, "INSERT INTO halts (reason, source) VALUES ($1, $2)", reason, source); err != nil {
		return err
	}
	return nil
}

// ResumeNow clears the halt. Positions are not touched.
// ErrNotOwner means a subsystem tried to clear a halt it did not create.
var ErrNotOwner = errors.New("account: halt was not created by this source")

// ResumeNow clears the halt. An empty source clears everything (a human
// action); a named source may only clear its own latest halt, so the news
// service can never release a manual kill switch.
func ResumeNow(ctx context.Context, pool *pgxpool.Pool, source string) error {
	if source != "" {
		var latest string
		err := pool.QueryRow(ctx, "SELECT source FROM halts WHERE cleared_at IS NULL ORDER BY id DESC LIMIT 1").Scan(&latest)
		if err != nil {
			if errors.Is(err, pgx.ErrNoRows) {
				return nil
			}
			return err
		}
		if latest != source {
			return ErrNotOwner
		}
	}
	if _, err := pool.Exec(ctx, "UPDATE accounts SET halted = false WHERE id = 1"); err != nil {
		return err
	}
	if source == "" {
		_, err := pool.Exec(ctx, "UPDATE halts SET cleared_at = now() WHERE cleared_at IS NULL")
		return err
	}
	_, err := pool.Exec(ctx, "UPDATE halts SET cleared_at = now() WHERE cleared_at IS NULL AND source = $1", source)
	return err
}

// CloseAll flattens every open position the broker reports.
func CloseAll(ctx context.Context, client *market.Client) error {
	positions, err := client.Positions(ctx)
	if err != nil {
		return err
	}
	for _, position := range positions {
		if _, err := client.Close(ctx, position.Ticket); err != nil {
			log.Printf("account: close %d failed: %v", position.Ticket, err)
		}
	}
	return nil
}