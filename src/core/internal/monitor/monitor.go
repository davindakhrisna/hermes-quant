// Package monitor closes the loop between broker positions and the trade ledger.
// A position that disappears at the broker was stopped out or took profit; the
// closing deal supplies the exit price, so the trade is recorded with its R.
package monitor

import (
	"context"
	"log"
	"strconv"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
)

type Monitor struct {
	pool   *pgxpool.Pool
	gw     *gateway.Gateway
	market *market.Client
}

func New(pool *pgxpool.Pool, gw *gateway.Gateway, client *market.Client) *Monitor {
	return &Monitor{pool: pool, gw: gw, market: client}
}

func (m *Monitor) Run(ctx context.Context, interval time.Duration) {
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if err := m.CheckOnce(ctx); err != nil {
				log.Printf("monitor: %v", err)
			}
		}
	}
}

// CheckOnce reconciles open positions against the broker. It never guesses an
// exit price: without a closing deal the row is left untouched and logged.
func (m *Monitor) CheckOnce(ctx context.Context) error {
	brokerPositions, err := m.market.Positions(ctx)
	if err != nil {
		return err
	}
	open := make(map[string]bool, len(brokerPositions))
	for _, position := range brokerPositions {
		open[strconv.FormatInt(position.Ticket, 10)] = true
	}

	rows, err := m.pool.Query(ctx, "SELECT ticket FROM positions")
	if err != nil {
		return err
	}
	var tracked []string
	for rows.Next() {
		var ticket string
		if err := rows.Scan(&ticket); err != nil {
			rows.Close()
			return err
		}
		tracked = append(tracked, ticket)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return err
	}
	rows.Close()

	missing := make([]string, 0)
	for _, ticket := range tracked {
		if !open[ticket] {
			missing = append(missing, ticket)
		}
	}
	if len(missing) == 0 {
		return nil
	}

	deals, err := m.market.Deals(ctx, 30)
	if err != nil {
		return err
	}
	type aggregatedExit struct {
		hasExit    bool
		weightedPx float64
		exitVol    float64
		lastPx     float64
		profit     float64
		commission float64
		swap       float64
	}
	byPos := make(map[string]*aggregatedExit)
	for _, deal := range deals {
		if deal.Position == 0 {
			continue
		}
		key := strconv.FormatInt(deal.Position, 10)
		agg, ok := byPos[key]
		if !ok {
			agg = &aggregatedExit{}
			byPos[key] = agg
		}
		// Include entry commissions/swaps (entry == 0) AND exit deals (1=OUT, 2=INOUT, 3=OUT_BY).
		agg.commission += deal.Commission
		agg.swap += deal.Swap
		if deal.Entry == 1 || deal.Entry == 2 || deal.Entry == 3 {
			agg.hasExit = true
			agg.profit += deal.Profit
			agg.weightedPx += deal.Price * deal.Volume
			agg.exitVol += deal.Volume
			agg.lastPx = deal.Price
		}
	}
	var firstErr error
	for _, ticket := range missing {
		agg, ok := byPos[ticket]
		if !ok || !agg.hasExit {
			log.Printf("monitor: position %s gone at broker without a closing deal", ticket)
			continue
		}
		exitPrice := agg.lastPx
		if agg.exitVol > 0 {
			exitPrice = agg.weightedPx / agg.exitVol
		}
		if _, err := m.gw.RecordCloseWithCosts(
			ctx, ticket, exitPrice, "sl/tp",
			agg.profit, agg.commission, agg.swap, true,
		); err != nil {
			log.Printf("monitor: failed to record exit for %s: %v", ticket, err)
			if firstErr == nil {
				firstErr = err
			}
			continue
		}
		log.Printf("monitor: recorded exit for %s at %v (profit=%.2f comm=%.2f swap=%.2f)",
			ticket, exitPrice, agg.profit, agg.commission, agg.swap)
	}
	return firstErr
}