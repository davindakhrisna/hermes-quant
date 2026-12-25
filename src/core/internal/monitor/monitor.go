// Package monitor closes the loop between broker positions and the trade ledger.
// A position that disappears at the broker was stopped out or took profit; the
// closing deal supplies the exit price, so the trade is recorded with its R.
package monitor

import (
	"context"
	"errors"
	"fmt"
	"log"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/account"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/risk"
)

type Monitor struct {
	pool      *pgxpool.Pool
	gw        *gateway.Gateway
	market    *market.Client
	now       func() time.Time
	onFlatten func(context.Context, string)
}

func New(pool *pgxpool.Pool, gw *gateway.Gateway, client *market.Client) *Monitor {
	return &Monitor{pool: pool, gw: gw, market: client, now: time.Now}
}

func (m *Monitor) SetOnFlatten(fn func(context.Context, string)) {
	m.onFlatten = fn
}

func (m *Monitor) Run(ctx context.Context, interval time.Duration) {
	// Run immediately on startup so a restart right before daily/weekend close
	// never misses an active flatten window.
	if err := m.CheckOnce(ctx); err != nil {
		log.Printf("monitor: %v", err)
	}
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

// CheckOnce reconciles open positions against the broker and enforces scheduled
// pre-close / weekend auto-flatten. Pre-close flattening runs FIRST so a
// transient /deals or reconciliation error can never cause a flatten to skip.
func (m *Monitor) CheckOnce(ctx context.Context) error {
	brokerPositions, err := m.market.Positions(ctx)
	if err != nil {
		return err
	}
	flattenErr := m.flattenForSchedule(ctx, brokerPositions)
	brokerPositions, err = m.market.Positions(ctx)
	if err != nil {
		return errors.Join(flattenErr, err)
	}

	open := make(map[string]bool, len(brokerPositions))
	for _, position := range brokerPositions {
		open[strconv.FormatInt(position.Ticket, 10)] = true
	}

	rows, err := m.pool.Query(ctx, "SELECT ticket FROM positions")
	if err != nil {
		if flattenErr != nil {
			return flattenErr
		}
		return err
	}
	var tracked []string
	for rows.Next() {
		var ticket string
		if err := rows.Scan(&ticket); err != nil {
			rows.Close()
			if flattenErr != nil {
				return flattenErr
			}
			return err
		}
		tracked = append(tracked, ticket)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		if flattenErr != nil {
			return flattenErr
		}
		return err
	}
	rows.Close()

	var reconcileErr error
	if untracked := account.UntrackedBrokerTickets(brokerPositions, tracked); len(untracked) > 0 {
		untrackedSet := make(map[string]bool, len(untracked))
		for _, t := range untracked {
			untrackedSet[t] = true
		}
		for _, pos := range brokerPositions {
			ticketStr := strconv.FormatInt(pos.Ticket, 10)
			if !untrackedSet[ticketStr] {
				continue
			}
			matched, rerr := m.gw.ReconcileLateFill(ctx, pos, m.market.Symbol)
			if rerr != nil {
				log.Printf("monitor: late-fill reconcile %s failed: %v", ticketStr, rerr)
				continue
			}
			if matched {
				log.Printf("monitor: auto-reconciled late broker fill %s (%s)", ticketStr, pos.Symbol)
				tracked = append(tracked, ticketStr)
			}
		}
	}
	if untracked := account.UntrackedBrokerTickets(brokerPositions, tracked); len(untracked) > 0 {
		reason := fmt.Sprintf("broker position(s) absent from ledger: %s", strings.Join(untracked, ", "))
		log.Printf("monitor: %s", reason)
		if herr := account.HaltNow(ctx, m.pool, reason, "monitor-reconcile"); herr != nil {
			reconcileErr = errors.Join(errors.New("monitor: "+reason), herr)
		} else {
			reconcileErr = errors.New("monitor: " + reason)
		}
	}

	missing := make([]string, 0)
	for _, ticket := range tracked {
		if !open[ticket] {
			missing = append(missing, ticket)
		}
	}
	if len(missing) == 0 {
		return errors.Join(flattenErr, reconcileErr)
	}

	deals, err := m.market.Deals(ctx, 30)
	if err != nil {
		return errors.Join(flattenErr, reconcileErr, err)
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
	if flattenErr != nil && firstErr == nil {
		firstErr = flattenErr
	}
	return errors.Join(firstErr, reconcileErr)
}

// flattenForSchedule closes open broker positions during active daily pre-close
// (16:45 ET, 15m before USTEC/XAUUSD 17:00 ET close) or Friday weekend flatten
// windows when enabled and execution_mode is autonomous/full. Assist mode never
// touches MT5 positions (the runner notifies the trader on WhatsApp instead).
func (m *Monitor) flattenForSchedule(ctx context.Context, brokerPositions []market.Position) error {
	if len(brokerPositions) == 0 {
		return nil
	}
	var noWeekendHolding, noOvernightHolding bool
	var executionMode string
	if err := m.pool.QueryRow(ctx, `
		SELECT no_weekend_holding, no_overnight_holding, execution_mode
		FROM account_guardrails
		WHERE account_id = 1`).Scan(&noWeekendHolding, &noOvernightHolding, &executionMode); err != nil {
		return err
	}
	if (!noWeekendHolding && !noOvernightHolding) || executionMode == "assist" {
		return nil
	}
	nowFn := m.now
	if nowFn == nil {
		nowFn = time.Now
	}
	now := nowFn().UTC()
	sw := risk.ScheduleWindow(now, risk.SchedulePolicy{
		NoWeekendHolding:   noWeekendHolding,
		NoOvernightHolding: noOvernightHolding,
	})
	if !sw.ShouldFlatten {
		return nil
	}
	reason := sw.FlattenReason
	if reason == "" {
		reason = "schedule-flatten"
	}

	openedByTicket := make(map[string]time.Time, len(brokerPositions))
	rows, err := m.pool.Query(ctx, "SELECT ticket, opened_at FROM positions")
	if err != nil {
		return err
	}
	for rows.Next() {
		var t string
		var openedAt time.Time
		if err := rows.Scan(&t, &openedAt); err != nil {
			rows.Close()
			return err
		}
		openedByTicket[t] = openedAt.UTC()
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return err
	}
	rows.Close()

	var firstErr error
	for _, pos := range brokerPositions {
		ticketStr := strconv.FormatInt(pos.Ticket, 10)
		// Respect prop-firm 35s Quick Strike hold between 16:45-16:54 ET;
		// from 16:55 ET onward ForceFlatten closes unconditionally before market close.
		if !sw.ForceFlatten {
			if openedAt, ok := openedByTicket[ticketStr]; ok && now.Sub(openedAt) < 35*time.Second {
				log.Printf("monitor: %s deferring %s (held %s < 35s Quick Strike floor)",
					reason, ticketStr, now.Sub(openedAt).Round(time.Second))
				continue
			}
		}
		price, err := m.market.Close(ctx, pos.Ticket)
		if err != nil {
			log.Printf("monitor: %s close %s failed: %v", reason, ticketStr, err)
			if firstErr == nil {
				firstErr = err
			}
			continue
		}
		costs, cerr := m.market.PositionCosts(ctx, pos.Ticket, 7)
		if cerr != nil || !costs.HasExit {
			err := cerr
			if err == nil {
				err = errors.New("closing deal not found")
			}
			log.Printf("monitor: %s closing costs for %s unavailable: %v", reason, ticketStr, err)
			if firstErr == nil {
				firstErr = fmt.Errorf("closing costs %s: %w", ticketStr, err)
			}
			continue
		}
		if _, rerr := m.gw.RecordCloseWithCosts(ctx, ticketStr, price, reason,
			costs.Profit, costs.Commission, costs.Swap, true); rerr != nil {
			log.Printf("monitor: %s record close %s failed: %v", reason, ticketStr, rerr)
			if firstErr == nil {
				firstErr = rerr
			}
			continue
		}
		if m.onFlatten != nil {
			m.onFlatten(ctx, ticketStr)
		}
		log.Printf("monitor: %s closed %s (%s) at %v (profit=%.2f comm=%.2f swap=%.2f)",
			reason, ticketStr, pos.Symbol, price, costs.Profit, costs.Commission, costs.Swap)
	}
	return firstErr
}
