// Package account keeps the account row in sync with the broker and enforces
// the hard-kill drawdown breaker.
package account

import (
	"context"
	"encoding/json"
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
	pool              *pgxpool.Pool
	client            *market.Client
	killDD            float64
	mu                sync.Mutex
	reconcileLateFill func(context.Context, market.Position) (bool, error)
	recordClose       func(context.Context, string, float64, string, market.PositionCosts) error
}

func New(pool *pgxpool.Pool, client *market.Client, killDD float64) *Syncer {
	return &Syncer{pool: pool, client: client, killDD: killDD}
}

func (s *Syncer) SetLateFillReconciler(fn func(context.Context, market.Position) (bool, error)) {
	s.reconcileLateFill = fn
}

func (s *Syncer) SetCloseRecorder(fn func(context.Context, string, float64, string, market.PositionCosts) error) {
	s.recordClose = fn
}

func brokerNameFromServer(server string) string {
	s := strings.TrimSpace(server)
	if s == "" {
		return ""
	}
	if i := strings.IndexAny(s, "-_ "); i > 0 {
		s = s[:i]
	}
	return strings.ToLower(strings.TrimSpace(s))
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
		SET broker = COALESCE(NULLIF($7, ''), broker),
		    broker_login = $1, broker_server = $2,
		    currency = COALESCE(NULLIF($3, ''), currency),
		    equity = $4, balance = $5, initial_equity = $4,
		    day_start_equity = $4, day_start_at = $6, day_pnl = 0,
		    week_start_equity = $4, week_start_at = $6, peak_equity = $4,
		    flow_cursor_ticket = NULL, halted = true
		WHERE id = 1`,
		acc.Login, server, acc.Currency, acc.Equity, acc.Balance, now, brokerNameFromServer(server)); err != nil {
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
	var flowErr error
	if flowCursor == nil || math.Abs(acc.Balance-prevBalance) > 0.005 {
		deals, err := s.client.Deals(ctx, flowLookbackDays)
		if err != nil {
			// Do not skip breaker evaluation because capital-flow history is
			// unavailable; if the ladder does not already halt, the unresolved
			// flow fails closed below.
			flowErr = fmt.Errorf("account: reading capital-flow deals: %w", err)
			log.Printf("%v (breaker evaluation continues; fail-closed halt if unresolved)", flowErr)
		} else if flowCursor == nil {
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
	var flowCursorArg any
	if flowCursor != nil {
		flowCursorArg = *flowCursor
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
			if err := s.pool.QueryRow(ctx, "SELECT halted FROM accounts WHERE id = 1").Scan(&halted); err != nil {
				return err
			}
		}
	}
	if weekAt == nil || now.Sub(*weekAt) >= 7*24*time.Hour {
		weekStart = acc.Equity
		weekAt = &dayBoundary
		// Resume policy A: a weekly halt clears itself when a new week starts.
		if halted && ResumeNow(ctx, s.pool, "account-weekly") == nil {
			if err := s.pool.QueryRow(ctx, "SELECT halted FROM accounts WHERE id = 1").Scan(&halted); err != nil {
				return err
			}
		}
	}
	if peak < acc.Equity {
		peak = acc.Equity
	}
	persistBalance := acc.Balance
	if flowErr != nil {
		// Keep the previous balance so the next sync still detects a balance
		// move and retries capital-flow reconciliation instead of losing it.
		persistBalance = prevBalance
	}
	if dayRolled {
		if _, err := s.pool.Exec(ctx, `UPDATE accounts SET equity = $1, balance = $2,
			broker = COALESCE(NULLIF($13, ''), broker),
			currency = COALESCE(NULLIF($3, ''), currency),
			broker_login = $11, broker_server = $12,
			initial_equity = $9,
			day_start_equity = $4, day_start_at = $5, day_pnl = 0,
			week_start_equity = $6, week_start_at = $7, peak_equity = $8,
			flow_cursor_ticket = $10 WHERE id = 1`,
			acc.Equity, persistBalance, acc.Currency, dayStart, dayAt, weekStart, weekAt, peak, initEq, flowCursorArg,
			acc.Login, strings.TrimSpace(acc.Server), brokerNameFromServer(acc.Server)); err != nil {
			return err
		}
	} else {
		// Do not clobber day_pnl updated concurrently by RecordCloseWithCosts.
		if _, err := s.pool.Exec(ctx, `UPDATE accounts SET equity = $1, balance = $2,
			broker = COALESCE(NULLIF($13, ''), broker),
			currency = COALESCE(NULLIF($3, ''), currency),
			broker_login = $11, broker_server = $12,
			initial_equity = $9,
			day_start_equity = $4, day_start_at = $5,
			week_start_equity = $6, week_start_at = $7, peak_equity = $8,
			flow_cursor_ticket = $10 WHERE id = 1`,
			acc.Equity, persistBalance, acc.Currency, dayStart, dayAt, weekStart, weekAt, peak, initEq, flowCursorArg,
			acc.Login, strings.TrimSpace(acc.Server), brokerNameFromServer(acc.Server)); err != nil {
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
			return errors.Join(flowErr, err)
		}
		if err := s.closeAllAndRecord(ctx, "halt:"+result.Source); err != nil {
			return errors.Join(flowErr, err)
		}
		return flowErr
	}
	if halted {
		reason := "halt-close"
		var activeSource string
		if err := s.pool.QueryRow(ctx, `SELECT source FROM halts WHERE cleared_at IS NULL ORDER BY id DESC LIMIT 1`).Scan(&activeSource); err == nil && strings.TrimSpace(activeSource) != "" {
			reason = "halt:" + strings.TrimSpace(activeSource)
		}
		if err := s.closeAllAndRecord(ctx, reason); err != nil {
			return errors.Join(flowErr, err)
		}
		if err := s.checkUntrackedPositions(ctx); err != nil {
			flowErr = errors.Join(flowErr, err)
		}
		return flowErr
	}
	if flowErr != nil {
		// Capital-flow data is unavailable while the balance moved; halting is
		// the only conservative choice because an unadjusted deposit could mask
		// drawdown in the breaker ladder.
		reason := "capital flow sync unavailable: " + flowErr.Error()
		if err := HaltNow(ctx, s.pool, reason, "account-sync"); err != nil {
			return errors.Join(flowErr, err)
		}
		if err := s.closeAllAndRecord(ctx, "halt:account-sync"); err != nil {
			return errors.Join(flowErr, err)
		}
		return flowErr
	}
	if err := s.checkUntrackedPositions(ctx); err != nil {
		flowErr = errors.Join(flowErr, err)
	}
	return flowErr
}

func (s *Syncer) checkUntrackedPositions(ctx context.Context) error {
	positions, err := s.client.Positions(ctx)
	if err != nil {
		return fmt.Errorf("account: reading broker positions: %w", err)
	}
	if len(positions) == 0 {
		return nil
	}
	rows, err := s.pool.Query(ctx, "SELECT ticket FROM positions")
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
	untracked := UntrackedBrokerTickets(positions, tracked)
	if len(untracked) > 0 && s.reconcileLateFill != nil {
		untrackedSet := make(map[string]bool, len(untracked))
		for _, t := range untracked {
			untrackedSet[t] = true
		}
		for _, pos := range positions {
			ticketStr := strconv.FormatInt(pos.Ticket, 10)
			if !untrackedSet[ticketStr] {
				continue
			}
			matched, rerr := s.reconcileLateFill(ctx, pos)
			if rerr != nil {
				log.Printf("account: late-fill reconcile %s failed: %v", ticketStr, rerr)
				continue
			}
			if matched {
				log.Printf("account: auto-reconciled late broker fill %s (%s)", ticketStr, pos.Symbol)
				tracked = append(tracked, ticketStr)
			}
		}
		untracked = UntrackedBrokerTickets(positions, tracked)
	}
	if len(untracked) == 0 {
		return nil
	}
	reason := fmt.Sprintf("broker position(s) absent from ledger: %s", strings.Join(untracked, ", "))
	if err := HaltNow(ctx, s.pool, reason, "account-reconcile"); err != nil {
		return errors.Join(errors.New("account: "+reason), err)
	}
	return errors.New("account: " + reason)
}

func (s *Syncer) closeAllAndRecord(ctx context.Context, reason string) error {
	if s.recordClose == nil {
		return CloseAll(ctx, s.client)
	}
	positions, err := s.client.Positions(ctx)
	if err != nil {
		return err
	}
	var errs []error
	for _, position := range positions {
		price, err := s.client.Close(ctx, position.Ticket)
		if err != nil {
			log.Printf("account: close %d failed: %v", position.Ticket, err)
			errs = append(errs, fmt.Errorf("ticket %d: %w", position.Ticket, err))
			continue
		}
		costs, cerr := s.client.PositionCosts(ctx, position.Ticket, 7)
		if cerr != nil || !costs.HasExit {
			log.Printf("account: closing costs for %d unavailable: %v", position.Ticket, cerr)
			continue
		}
		ticketStr := strconv.FormatInt(position.Ticket, 10)
		if rerr := s.recordClose(ctx, ticketStr, price, reason, costs); rerr != nil {
			log.Printf("account: record halt close %s skipped: %v", ticketStr, rerr)
		}
	}
	return errors.Join(errs...)
}

// UntrackedBrokerTickets returns broker position tickets that have no matching
// row in the local ledger. This is a fail-closed reconciliation mismatch.
func UntrackedBrokerTickets(positions []market.Position, tracked []string) []string {
	known := make(map[string]bool, len(tracked))
	for _, t := range tracked {
		known[strings.TrimSpace(t)] = true
	}
	seen := make(map[string]bool)
	var out []string
	for _, p := range positions {
		ticket := strconv.FormatInt(p.Ticket, 10)
		if known[ticket] || seen[ticket] {
			continue
		}
		seen[ticket] = true
		out = append(out, ticket)
	}
	return out
}

// HaltNow marks the account halted and records why atomically. Repeated calls
// are safe.
func HaltNow(ctx context.Context, pool *pgxpool.Pool, reason, source string) error {
	tx, err := pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	var currentlyHalted bool
	if err := tx.QueryRow(ctx, "SELECT halted FROM accounts WHERE id = 1 FOR UPDATE").Scan(&currentlyHalted); err != nil {
		return err
	}
	if _, err := tx.Exec(ctx, "UPDATE accounts SET halted = true WHERE id = 1"); err != nil {
		return err
	}
	insertHalt := !currentlyHalted
	if !insertHalt {
		var existing int
		if err := tx.QueryRow(ctx, `
			SELECT count(*) FROM halts
			WHERE cleared_at IS NULL AND source = $1 AND reason = $2`, source, reason).Scan(&existing); err != nil {
			return err
		}
		insertHalt = existing == 0
	}
	if insertHalt {
		if _, err := tx.Exec(ctx, "INSERT INTO halts (reason, source) VALUES ($1, $2)", reason, source); err != nil {
			return err
		}
	}
	if err := tx.Commit(ctx); err != nil {
		return err
	}
	if insertHalt {
		notifyHalt(ctx, pool, reason, source)
	}
	return nil
}

func notifyHalt(ctx context.Context, pool *pgxpool.Pool, reason, source string) {
	nctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
	defer cancel()
	var mode string
	var verified bool
	if err := pool.QueryRow(nctx, `
		SELECT g.execution_mode,
		       COALESCE((SELECT verified FROM whatsapp_config WHERE id = 1), false)
		FROM account_guardrails g
		WHERE g.account_id = 1`).Scan(&mode, &verified); err != nil {
		return
	}
	if !verified && mode != "assist" && mode != "full" {
		return
	}
	raw, err := json.Marshal(map[string]any{"source": source, "reason": reason})
	if err != nil {
		return
	}
	text := fmt.Sprintf("[HALT] (%s) %s\nLive trading is paused until resumed in the dashboard.", source, reason)
	if _, err := pool.Exec(nctx, `
		INSERT INTO notifications (workspace_id, kind, text, payload, chat_id)
		VALUES (NULL, 'halt', $1, $2, COALESCE((SELECT chat_id FROM whatsapp_config WHERE id = 1), ''))`,
		text, raw); err != nil {
		log.Printf("account: halt notification enqueue failed: %v", err)
	}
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
