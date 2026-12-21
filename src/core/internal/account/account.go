// Package account keeps the account row in sync with the broker and enforces
// the hard-kill drawdown breaker.
package account

import (
	"context"
	"errors"
	"fmt"
	"log"
	"math"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/breakers"
	"hermes-quant/core/internal/market"
)

// TradingDayStart computes the UTC start timestamp of the current trading day
// anchored to sessionStartUTC ("HH:MM"), per Invariant #5 (trading-day boundary
// = session start, not midnight). Invalid/empty inputs fall back to 00:00 UTC.
func TradingDayStart(sessionStartUTC string, now time.Time) time.Time {
	u := now.UTC()
	h, m := 0, 0
	if parts := strings.Split(sessionStartUTC, ":"); len(parts) == 2 {
		if ph, err1 := strconv.Atoi(parts[0]); err1 == nil && ph >= 0 && ph <= 23 {
			if pm, err2 := strconv.Atoi(parts[1]); err2 == nil && pm >= 0 && pm <= 59 {
				h, m = ph, pm
			}
		}
	}
	boundary := time.Date(u.Year(), u.Month(), u.Day(), h, m, 0, 0, time.UTC)
	if u.Before(boundary) {
		boundary = boundary.Add(-24 * time.Hour)
	}
	return boundary
}

type Syncer struct {
	pool   *pgxpool.Pool
	client *market.Client
	killDD float64
	mu     sync.Mutex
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

// BrokerAccountChanged reports whether the broker account identity differs
// from the stored binding. An unbound legacy row with prior synced state is
// treated as changed so switching accounts fails closed.
func BrokerAccountChanged(
	storedLogin *int64,
	storedServer string,
	login int64,
	server string,
	hasPriorState bool,
) bool {
	server = strings.TrimSpace(server)
	if storedLogin == nil || *storedLogin <= 0 || strings.TrimSpace(storedServer) == "" {
		return hasPriorState
	}
	return *storedLogin != login || strings.TrimSpace(storedServer) != server
}

func (s *Syncer) handleBrokerAccountChange(
	ctx context.Context,
	acc market.Account,
	storedLogin *int64,
	storedServer string,
	now time.Time,
) error {
	oldLabel := "unbound"
	if storedLogin != nil && *storedLogin > 0 {
		oldLabel = fmt.Sprintf("%d@%s", *storedLogin, strings.TrimSpace(storedServer))
	}
	server := strings.TrimSpace(acc.Server)
	reason := fmt.Sprintf(
		"broker account changed %s -> %d@%s; baselines reset and live trading locked",
		oldLabel, acc.Login, server,
	)
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	if _, err := tx.Exec(ctx, `
		UPDATE accounts
		SET broker_login = $1, broker_server = $2,
		    currency = COALESCE(NULLIF($3, ''), currency),
		    equity = $4, balance = $5, initial_equity = $4,
		    day_start_equity = $4, day_start_at = $6, day_pnl = 0,
		    week_start_equity = $4, week_start_at = $6, peak_equity = $4,
		    flow_cursor_ticket = NULL, halted = true
		WHERE id = 1`,
		acc.Login, server, acc.Currency, acc.Equity, acc.Balance, now); err != nil {
		return err
	}
	if _, err := tx.Exec(ctx, `
		INSERT INTO halts (reason, source) VALUES ($1, 'broker-account')`, reason); err != nil {
		return err
	}
	if _, err := tx.Exec(ctx, `
		UPDATE account_guardrails SET allow_live = false, updated_at = now()
		WHERE account_id = 1`); err != nil {
		return err
	}
	if err := tx.Commit(ctx); err != nil {
		return err
	}
	log.Printf("account: %s", reason)
	if err := CloseAll(ctx, s.client); err != nil {
		return fmt.Errorf("account: close positions after broker switch: %w", err)
	}
	return nil
}

// SyncOnce mirrors broker equity into Postgres and trips the kill switch when
// the day drawdown crosses the configured limit. It is idempotent.
func (s *Syncer) SyncOnce(ctx context.Context) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	acc, err := s.client.Account(ctx)
	if err != nil {
		return err
	}
	if acc.Equity <= 0 {
		return fmt.Errorf("account: ignoring non-positive equity %.4f from broker", acc.Equity)
	}
	now := time.Now().UTC()

	var halted bool
	var dayStart, weekStart, peak, prevBalance float64
	var initialEquity *float64
	var flowCursor *int64
	var dayAt, weekAt *time.Time
	var storedLogin *int64
	var storedServer string
	if err := s.pool.QueryRow(ctx, `SELECT halted, initial_equity, day_start_equity, day_start_at, week_start_equity, week_start_at, peak_equity, balance, flow_cursor_ticket, broker_login, broker_server
		FROM accounts WHERE id = 1`).
		Scan(&halted, &initialEquity, &dayStart, &dayAt, &weekStart, &weekAt, &peak, &prevBalance, &flowCursor, &storedLogin, &storedServer); err != nil {
		return err
	}
	hasPriorState := initialEquity != nil || prevBalance != 0 || flowCursor != nil
	if BrokerAccountChanged(storedLogin, storedServer, acc.Login, acc.Server, hasPriorState) {
		return s.handleBrokerAccountChange(ctx, acc, storedLogin, storedServer, now)
	}
	initEq := acc.Equity
	if initialEquity != nil && *initialEquity > 0 {
		initEq = *initialEquity
	}
	if flowCursor == nil || math.Abs(acc.Balance-prevBalance) > 0.005 {
		deals, err := s.client.Deals(ctx, flowLookbackDays)
		if err != nil {
			return fmt.Errorf("account: reading capital-flow deals: %w", err)
		}
		if flowCursor == nil {
			cursor := MaxDealTicket(deals)
			flowCursor = &cursor
		} else {
			flow, next := ExternalFlows(deals, *flowCursor)
			if next > *flowCursor {
				*flowCursor = next
			}
			if flow != 0 {
				initEq, dayStart, weekStart, peak = AdjustBaselines(initEq, dayStart, weekStart, peak, flow)
				log.Printf("account: external capital flow %.2f adjusted drawdown baselines", flow)
			}
		}
	}

	var sessionStart string
	if err := s.pool.QueryRow(ctx, `
		SELECT wc.session_start_utc
		FROM workspaces w JOIN workspace_configs wc ON wc.workspace_id = w.id
		WHERE w.status = 'live' LIMIT 1`).Scan(&sessionStart); err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return err
	}

	dayBoundary := TradingDayStart(sessionStart, now)
	dayRolled := dayAt == nil || dayAt.UTC().Before(dayBoundary)
	if dayRolled {
		dayStart = acc.Equity
		dayAt = &dayBoundary
		if halted && ResumeNow(ctx, s.pool, "account-daily") == nil {
			_ = s.pool.QueryRow(ctx, "SELECT halted FROM accounts WHERE id = 1").Scan(&halted)
		}
	}
	if weekAt == nil || now.Sub(*weekAt) >= 7*24*time.Hour {
		weekStart = acc.Equity
		weekAt = &dayBoundary
		// Resume policy A: a weekly halt clears itself when a new week starts.
		if halted && ResumeNow(ctx, s.pool, "account-weekly") == nil {
			_ = s.pool.QueryRow(ctx, "SELECT halted FROM accounts WHERE id = 1").Scan(&halted)
		}
	}
	if peak < acc.Equity {
		peak = acc.Equity
	}
	if dayRolled {
		if _, err := s.pool.Exec(ctx, `UPDATE accounts SET equity = $1, balance = $2,
			currency = COALESCE(NULLIF($3, ''), currency),
			broker_login = $11, broker_server = $12,
			initial_equity = $9,
			day_start_equity = $4, day_start_at = $5, day_pnl = 0,
			week_start_equity = $6, week_start_at = $7, peak_equity = $8,
			flow_cursor_ticket = $10 WHERE id = 1`,
			acc.Equity, acc.Balance, acc.Currency, dayStart, dayAt, weekStart, weekAt, peak, initEq, *flowCursor,
			acc.Login, strings.TrimSpace(acc.Server)); err != nil {
			return err
		}
	} else {
		// Do not clobber day_pnl updated concurrently by RecordCloseWithCosts.
		if _, err := s.pool.Exec(ctx, `UPDATE accounts SET equity = $1, balance = $2,
			currency = COALESCE(NULLIF($3, ''), currency),
			broker_login = $11, broker_server = $12,
			initial_equity = $9,
			day_start_equity = $4, day_start_at = $5,
			week_start_equity = $6, week_start_at = $7, peak_equity = $8,
			flow_cursor_ticket = $10 WHERE id = 1`,
			acc.Equity, acc.Balance, acc.Currency, dayStart, dayAt, weekStart, weekAt, peak, initEq, *flowCursor,
			acc.Login, strings.TrimSpace(acc.Server)); err != nil {
			return err
		}
	}

	var dailyDD, weeklyDD, killDD, profitTarget float64
	var ddMode string
	if err := s.pool.QueryRow(ctx, `SELECT daily_dd_pct, weekly_dd_pct, kill_dd_pct, dd_mode, profit_target_pct FROM account_guardrails WHERE account_id = 1`).
		Scan(&dailyDD, &weeklyDD, &killDD, &ddMode, &profitTarget); err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return err
	}
	if killDD <= 0 {
		killDD = s.killDD
	}

	result := breakers.EvaluateWithLimits(breakers.State{
		Equity: acc.Equity, InitialEquity: initEq, DayStart: dayStart, WeekStart: weekStart, Peak: peak,
	}, breakers.Limits{
		DailyPct:        dailyDD,
		WeeklyPct:       weeklyDD,
		ReviewPct:       breakers.ReviewPct,
		KillPct:         killDD,
		DDMode:          ddMode,
		ProfitTargetPct: profitTarget,
	})
	if result.Review {
		log.Printf("account: drawdown review band, peak %.2f%% week %.2f%%", result.PeakPct, result.WeekPct)
	}
	if !halted && result.Halt {
		log.Printf("account: %s, peak %.2f%% week %.2f%%", result.Reason, result.PeakPct, result.WeekPct)
		if err := HaltNow(ctx, s.pool, result.Reason, result.Source); err != nil {
			return err
		}
		return CloseAll(ctx, s.client)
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

// ResumeNow clears halts atomically. An empty source clears every active halt
// (human action); a named source clears only its own active halt(s) and keeps
// accounts.halted=true whenever any other source's halt remains uncleared.
func ResumeNow(ctx context.Context, pool *pgxpool.Pool, source string) error {
	tx, err := pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	// Serialize halt/resume transitions on the singleton account row.
	var currentlyHalted bool
	if err := tx.QueryRow(ctx, "SELECT halted FROM accounts WHERE id = 1 FOR UPDATE").Scan(&currentlyHalted); err != nil {
		return err
	}

	if source == "" {
		if _, err := tx.Exec(ctx, "UPDATE halts SET cleared_at = now() WHERE cleared_at IS NULL"); err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, "UPDATE accounts SET halted = false WHERE id = 1"); err != nil {
			return err
		}
		return tx.Commit(ctx)
	}

	tag, err := tx.Exec(ctx, "UPDATE halts SET cleared_at = now() WHERE cleared_at IS NULL AND source = $1", source)
	if err != nil {
		return err
	}
	var remaining int
	if err := tx.QueryRow(ctx, "SELECT count(*) FROM halts WHERE cleared_at IS NULL").Scan(&remaining); err != nil {
		return err
	}
	if tag.RowsAffected() == 0 && remaining > 0 {
		return ErrNotOwner
	}
	if remaining == 0 {
		if _, err := tx.Exec(ctx, "UPDATE accounts SET halted = false WHERE id = 1"); err != nil {
			return err
		}
	}
	return tx.Commit(ctx)
}

// CloseAll flattens every open position the broker reports and returns any
// close error instead of silently claiming success.
func CloseAll(ctx context.Context, client *market.Client) error {
	positions, err := client.Positions(ctx)
	if err != nil {
		return err
	}
	var errs []error
	for _, position := range positions {
		if _, err := client.Close(ctx, position.Ticket); err != nil {
			log.Printf("account: close %d failed: %v", position.Ticket, err)
			errs = append(errs, fmt.Errorf("ticket %d: %w", position.Ticket, err))
		}
	}
	return errors.Join(errs...)
}
