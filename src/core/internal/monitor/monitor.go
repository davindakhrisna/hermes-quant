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

	deals, err := m.market.Deals(ctx, 7)
	if err != nil {
		return err
	}
	exitByPosition := make(map[string]market.Deal)
	for _, deal := range deals {
		// entry 1 = deal closing an existing position
		if deal.Entry == 1 && deal.Position != 0 {
			exitByPosition[strconv.FormatInt(deal.Position, 10)] = deal
		}
	}
	for _, ticket := range missing {
		deal, ok := exitByPosition[ticket]
		if !ok {
			log.Printf("monitor: position %s gone at broker without a closing deal", ticket)
			continue
		}
		if _, err := m.gw.RecordCloseWithCosts(
			ctx, ticket, deal.Price, "sl/tp",
			deal.Profit, deal.Commission, deal.Swap, true,
		); err != nil {
			return err
		}
		log.Printf("monitor: recorded exit for %s at %v (net profit=%.2f comm=%.2f swap=%.2f)",
			ticket, deal.Price, deal.Profit, deal.Commission, deal.Swap)
	}
	return nil
}