// Package recorder keeps the bars table current from the MT5 bridge.
package recorder

import (
	"context"
	"log"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/market"
)

const barsRetention = 5000

type Recorder struct {
	pool      *pgxpool.Pool
	client    *market.Client
	lastPrune time.Time
}

func New(pool *pgxpool.Pool, client *market.Client) *Recorder {
	return &Recorder{pool: pool, client: client}
}

// Run polls the live workspace configuration and records recent bars.
func (r *Recorder) Run(ctx context.Context, interval time.Duration) {
	if err := r.sync(ctx); err != nil {
		log.Printf("recorder: %v", err)
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if err := r.sync(ctx); err != nil {
				log.Printf("recorder: %v", err)
			}
			if time.Since(r.lastPrune) >= 30*time.Minute {
				r.lastPrune = time.Now()
				r.prune(ctx)
			}
		}
	}
}

// prune keeps the newest barsRetention bars per symbol and timeframe.
func (r *Recorder) prune(ctx context.Context) {
	_, err := r.pool.Exec(ctx, `
		DELETE FROM bars b
		WHERE b.ts < (
			SELECT same.ts FROM bars same
			WHERE same.symbol = b.symbol AND same.timeframe = b.timeframe
			ORDER BY same.ts DESC OFFSET $1 LIMIT 1
		)`, barsRetention)
	if err != nil {
		log.Printf("recorder: prune: %v", err)
	}
}

func (r *Recorder) sync(ctx context.Context) error {
	rows, err := r.pool.Query(ctx, `
		SELECT c.broker_symbol, c.timeframe
		FROM workspace_configs c
		JOIN workspaces w ON w.id = c.workspace_id
		WHERE w.status = 'live'`)
	if err != nil {
		return err
	}
	defer rows.Close()

	type target struct{ symbol, timeframe string }
	var targets []target
	for rows.Next() {
		var t target
		if err := rows.Scan(&t.symbol, &t.timeframe); err != nil {
			return err
		}
		targets = append(targets, t)
	}
	if err := rows.Err(); err != nil {
		return err
	}

	for _, t := range targets {
		bars, err := r.client.Bars(ctx, t.symbol, t.timeframe, 3000)
		if err != nil {
			return err
		}
		for _, b := range bars {
			if _, err := r.pool.Exec(ctx, `
				INSERT INTO bars (symbol, timeframe, ts, open, high, low, close, volume)
				VALUES ($1, $2, to_timestamp($3), $4, $5, $6, $7, $8)
				ON CONFLICT (symbol, timeframe, ts) DO UPDATE SET
				  open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low,
				  close = EXCLUDED.close, volume = EXCLUDED.volume`,
				t.symbol, t.timeframe, b.TS, b.Open, b.High, b.Low, b.Close, b.Volume); err != nil {
				return err
			}
		}
	}
	return nil
}
