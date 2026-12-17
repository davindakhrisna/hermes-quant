// Package recorder keeps the bars table current from the MT5 bridge.
package recorder

import (
	"context"
	"log"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/market"
)

const barsRetention = 20000

// researchTimeframes are recorded alongside the live workspace's timeframe so
// WFO and RSI sweeps across M5/M15/H1 read warm Postgres history without
// hammering the MT5 RPyC bridge.
var researchTimeframes = []string{"M5", "M15", "H1"}

type Recorder struct {
	pool             *pgxpool.Pool
	client           *market.Client
	lastPrune        time.Time
	lastResearchSync time.Time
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
	// Also record bars for active draft forward tests so shadow evaluation sees
	// fresh bars even for symbols/timeframes different from the live workspace.
	rows, err := r.pool.Query(ctx, `
		SELECT c.broker_symbol, c.timeframe
		FROM workspace_configs c
		JOIN workspaces w ON w.id = c.workspace_id
		WHERE w.status = 'live'
		UNION
		SELECT c.broker_symbol, c.timeframe
		FROM workspace_configs c
		JOIN workspaces w ON w.id = c.workspace_id
		JOIN forward_tests ft ON ft.workspace_id = w.id
		WHERE w.status IN ('draft', 'paper') AND ft.status = 'running'`)
	if err != nil {
		return err
	}
	defer rows.Close()

	type target struct {
		symbol    string
		timeframe string
		count     int
	}
	seen := make(map[string]bool)
	var targets []target
	includeResearch := time.Since(r.lastResearchSync) >= 5*time.Minute
	for rows.Next() {
		var sym, tf string
		if err := rows.Scan(&sym, &tf); err != nil {
			return err
		}
		key := sym + "|" + tf
		if !seen[key] {
			seen[key] = true
			targets = append(targets, target{symbol: sym, timeframe: tf, count: 3000})
		}
		if includeResearch {
			for _, rtf := range researchTimeframes {
				rkey := sym + "|" + rtf
				if !seen[rkey] {
					seen[rkey] = true
					targets = append(targets, target{symbol: sym, timeframe: rtf, count: 1500})
				}
			}
		}
	}
	if err := rows.Err(); err != nil {
		return err
	}
	if includeResearch && len(targets) > 0 {
		r.lastResearchSync = time.Now()
	}

	const upsertSQL = `
		INSERT INTO bars (symbol, timeframe, ts, open, high, low, close, volume)
		VALUES ($1, $2, to_timestamp($3), $4, $5, $6, $7, $8)
		ON CONFLICT (symbol, timeframe, ts) DO UPDATE SET
		  open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low,
		  close = EXCLUDED.close, volume = EXCLUDED.volume`

	for _, t := range targets {
		bars, err := r.client.Bars(ctx, t.symbol, t.timeframe, t.count)
		if err != nil {
			log.Printf("recorder: fetch %s/%s failed: %v", t.symbol, t.timeframe, err)
			continue
		}
		if len(bars) == 0 {
			continue
		}
		batch := &pgx.Batch{}
		for _, b := range bars {
			batch.Queue(upsertSQL, t.symbol, t.timeframe, b.TS, b.Open, b.High, b.Low, b.Close, b.Volume)
		}
		br := r.pool.SendBatch(ctx, batch)
		for range bars {
			if _, err := br.Exec(); err != nil {
				_ = br.Close()
				return err
			}
		}
		if err := br.Close(); err != nil {
			return err
		}
	}
	return nil
}
