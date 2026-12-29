package mt5instances

import (
	"context"
	"fmt"
	"log"
	"strconv"
	"strings"
	"time"

	"hermes-quant/core/internal/account"
	"hermes-quant/core/internal/brokerconfig"
	"hermes-quant/core/internal/market"
)

func (s *Service) RunSync(ctx context.Context, interval time.Duration) {
	if err := s.SyncOnce(ctx); err != nil {
		log.Printf("mt5instances: sync: %v", err)
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if err := s.SyncOnce(ctx); err != nil {
				log.Printf("mt5instances: sync: %v", err)
			}
		}
	}
}

func (s *Service) SyncOnce(ctx context.Context) error {
	s.syncMu.Lock()
	defer s.syncMu.Unlock()

	if err := s.syncPrimaryMetadata(ctx); err != nil {
		log.Printf("mt5instances: primary metadata sync: %v", err)
	}
	if s.baseMarket == nil {
		return nil
	}

	rows, err := s.pool.Query(ctx, "SELECT "+instanceColumns+" FROM mt5_instances WHERE is_primary = FALSE ORDER BY id ASC")
	if err != nil {
		return err
	}
	var secondaries []Instance
	for rows.Next() {
		if inst, err := scanInstance(rows); err == nil {
			secondaries = append(secondaries, inst)
		}
	}
	rows.Close()

	defaults := s.loadDefaultGuardrails(ctx)
	var sessionStart string
	_ = s.pool.QueryRow(ctx, `
		SELECT wc.session_start_utc
		FROM workspaces w
		JOIN workspace_configs wc ON wc.workspace_id = w.id
		WHERE w.status = 'live' LIMIT 1`).Scan(&sessionStart)

	now := s.now().UTC()
	for _, inst := range secondaries {
		s.syncSecondary(ctx, inst, defaults, sessionStart, now)
	}
	return nil
}

func (s *Service) syncPrimaryMetadata(ctx context.Context) error {
	var login *int64
	var server, currency string
	var balance, equity, dayStart, dayPnL, peak float64
	var halted bool
	if err := s.pool.QueryRow(ctx, `
		SELECT broker_login, broker_server, currency, balance, equity,
		       day_start_equity, day_pnl, peak_equity, halted
		FROM accounts WHERE id = 1`).
		Scan(&login, &server, &currency, &balance, &equity, &dayStart, &dayPnL, &peak, &halted); err != nil {
		return err
	}
	var marginFree *float64
	var leverage *int64
	if s.baseMarket != nil {
		sctx, cancel := context.WithTimeout(ctx, 15*time.Second)
		acc, err := s.baseMarket.Account(sctx)
		cancel()
		if err != nil {
			return fmt.Errorf("mt5instances: primary broker account: %w", err)
		}
		lev := acc.Leverage
		marginFree = &acc.MarginFree
		leverage = &lev
	}
	haltReason := ""
	if halted {
		if err := s.pool.QueryRow(ctx, `
			SELECT COALESCE((
				SELECT reason FROM halts
				WHERE cleared_at IS NULL ORDER BY id DESC LIMIT 1
			), '')`).Scan(&haltReason); err != nil {
			return err
		}
	}
	settings, _ := brokerconfig.Load(ctx, s.pool)
	mode := settings.TradingMode
	if mode == "" {
		mode = "NORMAL"
	}
	_, err := s.pool.Exec(ctx, `
		UPDATE mt5_instances
		SET broker_login = $1, broker_server = $2, currency = $3,
		    balance = $4, equity = $5, margin_free = COALESCE($13::numeric, margin_free),
		    leverage = COALESCE($14::integer, leverage),
		    day_start_equity = $6, day_pnl = $7,
		    peak_equity = $8, halted = $9, halt_reason = $15, trading_mode = $10,
		    tz_offset_seconds = $11, tz_dst_zone = $12,
		    last_sync_at = now(), updated_at = now()
		WHERE is_primary = TRUE`,
		login, server, currency, balance, equity, dayStart, dayPnL, peak, halted,
		mode, settings.TZOffsetSeconds, settings.TZDSTZone,
		marginFree, leverage, haltReason,
	)
	return err
}

func (s *Service) syncSecondary(ctx context.Context, inst Instance, defaults defaultGuardrails, sessionStart string, now time.Time) {
	sctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()

	client := s.ClientFor(inst)
	acc, err := client.Account(sctx)
	if err != nil {
		_, _ = s.pool.Exec(ctx, `
			UPDATE mt5_instances SET last_error = $1, updated_at = now() WHERE id = $2`,
			err.Error(), inst.ID)
		return
	}

	server := strings.TrimSpace(acc.Server)
	hasPrior := inst.LastSyncAt != nil && inst.PeakEquity > 0
	if account.BrokerAccountChanged(inst.BrokerLogin, inst.BrokerServer, acc.Login, server, hasPrior) {
		reason := fmt.Sprintf("broker account changed to %d@%s; secondary halted", acc.Login, server)
		_, _ = s.pool.Exec(ctx, `
			UPDATE mt5_instances
			SET broker_login = $1, broker_server = $2, currency = COALESCE(NULLIF($3, ''), currency),
			    balance = $4, equity = $5, margin_free = $6, leverage = $7,
			    day_start_equity = $5, day_start_at = $8, day_pnl = 0, peak_equity = $5,
			    halted = TRUE, halt_reason = $9, last_sync_at = $8, last_error = '', updated_at = $8
			WHERE id = $10`,
			acc.Login, server, acc.Currency, acc.Balance, acc.Equity, acc.MarginFree, acc.Leverage,
			now, reason, inst.ID,
		)
		return
	}

	dayStart := inst.DayStartEquity
	dayBoundary := account.TradingDayStart(sessionStart, now)
	var storedDayStartAt *time.Time
	_ = s.pool.QueryRow(ctx, "SELECT day_start_at FROM mt5_instances WHERE id = $1", inst.ID).Scan(&storedDayStartAt)
	dayStartAt := dayBoundary
	if dayStart <= 0 || storedDayStartAt == nil || storedDayStartAt.Before(dayBoundary) {
		dayStart = acc.Equity
		dayStartAt = now
	} else {
		dayStartAt = *storedDayStartAt
	}

	peak := inst.PeakEquity
	if acc.Equity > peak {
		peak = acc.Equity
	}
	dayPnL := acc.Equity - dayStart

	dailyDD := defaults.DailyDDPct
	if inst.DailyDDPct != nil && *inst.DailyDDPct > 0 {
		dailyDD = *inst.DailyDDPct
	}
	killDD := defaults.KillDDPct
	if inst.KillDDPct != nil && *inst.KillDDPct > 0 {
		killDD = *inst.KillDDPct
	}

	halted := inst.Halted
	haltReason := inst.HaltReason
	ddReason := checkInstanceDrawdown(Instance{PeakEquity: peak, DayStartEquity: dayStart}, acc.Equity, dailyDD, killDD)
	if ddReason != "" && !halted {
		halted = true
		haltReason = ddReason
		if strings.HasPrefix(ddReason, "kill drawdown") {
			if cerr := account.CloseAll(sctx, client); cerr != nil {
				log.Printf("mt5instances: close-all on kill DD for %s failed: %v", inst.Slug, cerr)
			}
		}
	}

	_, _ = s.pool.Exec(ctx, `
		UPDATE mt5_instances
		SET broker_login = $1, broker_server = $2, currency = COALESCE(NULLIF($3, ''), currency),
		    balance = $4, equity = $5, margin_free = $6, leverage = $7,
		    day_start_equity = $8, day_start_at = $9, day_pnl = $10, peak_equity = $11,
		    halted = $12, halt_reason = $13, last_sync_at = $14, last_error = '', updated_at = $14
		WHERE id = $15`,
		acc.Login, server, acc.Currency,
		acc.Balance, acc.Equity, acc.MarginFree, acc.Leverage,
		dayStart, dayStartAt, dayPnL, peak,
		halted, haltReason, now, inst.ID,
	)

	s.reconcileSecondaryPositions(sctx, inst, client)
}

func (s *Service) reconcileSecondaryPositions(ctx context.Context, inst Instance, client *market.Client) {
	rows, err := s.pool.Query(ctx, `
		SELECT id, ticket FROM mt5_instance_executions
		WHERE instance_id = $1 AND state = 'open' AND ticket <> ''`, inst.ID)
	if err != nil {
		return
	}
	type openExec struct {
		id     int64
		ticket string
	}
	var tracked []openExec
	for rows.Next() {
		var ex openExec
		if rows.Scan(&ex.id, &ex.ticket) == nil {
			tracked = append(tracked, ex)
		}
	}
	rows.Close()
	if len(tracked) == 0 {
		return
	}

	positions, err := client.Positions(ctx)
	if err != nil {
		return
	}
	openSet := make(map[string]bool, len(positions))
	for _, pos := range positions {
		openSet[strconv.FormatInt(pos.Ticket, 10)] = true
	}

	for _, ex := range tracked {
		if openSet[ex.ticket] {
			continue
		}
		var closePrice *float64
		var profit *float64
		if tid, perr := strconv.ParseInt(ex.ticket, 10, 64); perr == nil && tid > 0 {
			if costs, cerr := client.PositionCosts(ctx, tid, 14); cerr == nil && costs.HasExit {
				if costs.ExitPrice > 0 {
					cp := costs.ExitPrice
					closePrice = &cp
				}
				net := costs.Profit + costs.Commission + costs.Swap
				profit = &net
			}
		}
		_, _ = s.pool.Exec(ctx, `
			UPDATE mt5_instance_executions
			SET state = 'closed', close_price = $1, profit = $2, closed_at = now()
			WHERE id = $3`, closePrice, profit, ex.id)
	}
}
