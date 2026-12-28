package mt5instances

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

	"hermes-quant/core/internal/account"
	"hermes-quant/core/internal/canonical"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/sizing"
)

type defaultGuardrails struct {
	MaxRiskPct float64
	DailyDDPct float64
	KillDDPct  float64
}

func (s *Service) loadDefaultGuardrails(ctx context.Context) defaultGuardrails {
	def := defaultGuardrails{MaxRiskPct: 0.5, DailyDDPct: 3.0, KillDDPct: 20.0}
	_ = s.pool.QueryRow(ctx, `
		SELECT max_risk_pct, daily_dd_pct, kill_dd_pct
		FROM account_guardrails WHERE account_id = 1`).
		Scan(&def.MaxRiskPct, &def.DailyDDPct, &def.KillDDPct)
	return def
}

func (s *Service) listEnabledSecondaries(ctx context.Context) ([]Instance, error) {
	rows, err := s.pool.Query(ctx,
		"SELECT "+instanceColumns+" FROM mt5_instances WHERE is_primary = FALSE AND enabled = TRUE ORDER BY id ASC")
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []Instance
	for rows.Next() {
		inst, err := scanInstance(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, inst)
	}
	return out, rows.Err()
}

// FanOutPlace mirrors a confirmed primary fill across all enabled secondary MT5
// instances. Each instance computes its own symbol, lot size, and isolated risk
// guardrails so a failure on one account never disrupts primary or peers.
func (s *Service) FanOutPlace(ctx context.Context, order FanoutOrder) []FanoutResult {
	if s == nil || s.baseMarket == nil {
		return nil
	}
	secondaries, err := s.listEnabledSecondaries(ctx)
	if err != nil {
		log.Printf("mt5instances: list enabled secondaries: %v", err)
		return nil
	}
	if len(secondaries) == 0 {
		return nil
	}
	defaults := s.loadDefaultGuardrails(ctx)
	results := make([]FanoutResult, len(secondaries))
	var wg sync.WaitGroup
	for i, inst := range secondaries {
		wg.Add(1)
		go func(idx int, target Instance) {
			defer wg.Done()
			execCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 40*time.Second)
			defer cancel()
			results[idx] = s.executeOnInstance(execCtx, target, order, defaults)
		}(i, inst)
	}
	wg.Wait()
	return results
}

func (s *Service) executeOnInstance(ctx context.Context, inst Instance, order FanoutOrder, defaults defaultGuardrails) FanoutResult {
	res := FanoutResult{InstanceSlug: inst.Slug}
	idemKey := strings.TrimSpace(order.IdemKey)
	if idemKey == "" {
		idemKey = fmt.Sprintf("intent-%d-ticket-%s", order.IntentID, order.PrimaryTicket)
	}

	var execID int64
	var intentIDArg *int64
	if order.IntentID > 0 {
		id := order.IntentID
		intentIDArg = &id
	}
	var wsIDArg *int64
	if order.WorkspaceID > 0 {
		id := order.WorkspaceID
		wsIDArg = &id
	}

	err := s.pool.QueryRow(ctx, `
		INSERT INTO mt5_instance_executions (
			instance_id, intent_id, primary_ticket, idem_key, workspace_id,
			instrument, symbol, side, state
		) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'pending')
		ON CONFLICT (instance_id, idem_key) DO NOTHING
		RETURNING id`,
		inst.ID, intentIDArg, order.PrimaryTicket, idemKey, wsIDArg,
		order.Instrument, order.Symbol, order.Side,
	).Scan(&execID)
	if errors.Is(err, pgx.ErrNoRows) {
		res.State = "duplicate"
		return res
	}
	if err != nil {
		res.State = "failed"
		res.Error = fmt.Sprintf("record pending execution: %v", err)
		return res
	}

	failExec := func(state, reason string) FanoutResult {
		_, _ = s.pool.Exec(ctx, `
			UPDATE mt5_instance_executions
			SET state = $1, error_message = $2
			WHERE id = $3`, state, reason, execID)
		_, _ = s.pool.Exec(ctx, `
			UPDATE mt5_instances SET last_error = $1, updated_at = now() WHERE id = $2`,
			reason, inst.ID)
		res.State = state
		res.Error = reason
		return res
	}

	if inst.Halted {
		reason := "account halted"
		if inst.HaltReason != "" {
			reason = "account halted: " + inst.HaltReason
		}
		return failExec("skipped", reason)
	}

	client := s.ClientFor(inst)
	acc, err := client.Account(ctx)
	if err != nil {
		return failExec("failed", fmt.Sprintf("account fetch failed: %v", err))
	}
	if acc.Equity <= 0 {
		return failExec("skipped", "non-positive account equity")
	}

	riskPct := defaults.MaxRiskPct
	if inst.MaxRiskPct != nil && *inst.MaxRiskPct > 0 {
		riskPct = *inst.MaxRiskPct
	}
	dailyDD := defaults.DailyDDPct
	if inst.DailyDDPct != nil && *inst.DailyDDPct > 0 {
		dailyDD = *inst.DailyDDPct
	}
	killDD := defaults.KillDDPct
	if inst.KillDDPct != nil && *inst.KillDDPct > 0 {
		killDD = *inst.KillDDPct
	}

	if reason := checkInstanceDrawdown(inst, acc.Equity, dailyDD, killDD); reason != "" {
		_, _ = s.pool.Exec(ctx, `
			UPDATE mt5_instances
			SET halted = TRUE, halt_reason = $1, equity = $2, balance = $3, updated_at = now()
			WHERE id = $4`, reason, acc.Equity, acc.Balance, inst.ID)
		return failExec("skipped", reason)
	}

	resolvedSymbol, symInfo, err := resolveInstanceSymbol(ctx, client, order.Instrument, order.Symbol)
	if err != nil {
		return failExec("rejected", err.Error())
	}
	res.Symbol = resolvedSymbol

	tick, err := client.Price(ctx, resolvedSymbol)
	if err != nil {
		return failExec("failed", fmt.Sprintf("quote fetch failed for %s: %v", resolvedSymbol, err))
	}
	liveEntry := tick.Ask
	if order.Side == "sell" {
		liveEntry = tick.Bid
	}
	if liveEntry <= 0 {
		return failExec("failed", fmt.Sprintf("invalid live quote for %s", resolvedSymbol))
	}

	secSL, secTP, err := adaptLevels(order.Side, order.EntryPrice, order.SL, order.TP, liveEntry, symInfo.TickSize, symInfo.Digits)
	if err != nil {
		return failExec("rejected", err.Error())
	}

	volume, err := sizing.Volume(
		acc.Equity, riskPct, liveEntry, secSL,
		symInfo.TickSize, symInfo.TickValue,
		symInfo.VolumeStep, symInfo.VolumeMin, symInfo.VolumeMax,
	)
	if err != nil {
		return failExec("rejected", err.Error())
	}
	actualRisk := sizing.ActualRiskPct(acc.Equity, volume, liveEntry, secSL, symInfo.TickSize, symInfo.TickValue)
	if actualRisk > riskPct*minLotOvershootFactor {
		return failExec("rejected", fmt.Sprintf("min lot %.4g risks %.2f%% > allowed %.2f%%", volume, actualRisk, riskPct*minLotOvershootFactor))
	}
	if acc.MarginFree > 0 && (symInfo.MarginPerLot > 0 || (acc.Leverage > 0 && symInfo.ContractSize > 0)) {
		reqMargin := sizing.EffectiveRequiredMargin(symInfo.MarginPerLot, liveEntry, symInfo.ContractSize, volume, float64(acc.Leverage))
		if reqMargin > acc.MarginFree*maxMarginUsageRatio {
			return failExec("rejected", fmt.Sprintf("required margin %.2f exceeds 80%% of free margin %.2f", reqMargin, acc.MarginFree))
		}
	}

	placeRes, err := client.Place(ctx, market.OrderRequest{
		Symbol:  resolvedSymbol,
		Side:    order.Side,
		Volume:  volume,
		SL:      secSL,
		TP:      secTP,
		Comment: "hermes-quant",
	})
	if err != nil {
		if market.IsRejectedError(err) {
			return failExec("rejected", err.Error())
		}
		return failExec("unknown", err.Error())
	}
	if placeRes.Retcode != 10009 {
		if market.RetcodeDefinitelyRejected(placeRes.Retcode) {
			return failExec("rejected", fmt.Sprintf("broker rejected retcode %d", placeRes.Retcode))
		}
		return failExec("unknown", fmt.Sprintf("broker ambiguous retcode %d", placeRes.Retcode))
	}
	if placeRes.Ticket <= 0 || placeRes.Price <= 0 {
		return failExec("unknown", fmt.Sprintf("invalid fill ticket=%d price=%v", placeRes.Ticket, placeRes.Price))
	}

	ticketStr := strconv.FormatInt(placeRes.Ticket, 10)
	_, _ = s.pool.Exec(ctx, `
		UPDATE mt5_instance_executions
		SET symbol = $1, volume = $2, ticket = $3, open_price = $4, sl = $5, tp = $6,
		    state = 'open', error_message = ''
		WHERE id = $7`,
		resolvedSymbol, volume, ticketStr, placeRes.Price, secSL, secTP, execID)
	_, _ = s.pool.Exec(ctx, `
		UPDATE mt5_instances
		SET equity = $1, balance = $2, margin_free = $3, last_error = '', updated_at = now()
		WHERE id = $4`,
		acc.Equity, acc.Balance, acc.MarginFree, inst.ID)

	res.State = "open"
	res.Ticket = ticketStr
	res.Volume = volume
	res.Price = placeRes.Price
	return res
}

// FanOutModify propagates SL/TP modifications from a primary ticket to all
// linked open secondary executions, translating SL/TP offsets cleanly when
// brokers quote slightly different prices.
func (s *Service) FanOutModify(ctx context.Context, primaryTicket string, primaryOpen, newSL, newTP float64) {
	if s == nil || s.baseMarket == nil || strings.TrimSpace(primaryTicket) == "" {
		return
	}
	type linkedExec struct {
		execID    int64
		inst      Instance
		ticket    int64
		symbol    string
		side      string
		openPrice float64
		curSL     float64
		curTP     float64
	}
	rows, err := s.pool.Query(ctx, `
		SELECT e.id, e.ticket, e.symbol, e.side, e.open_price, e.sl, e.tp,
		       i.id, i.slug, i.name, i.container_name, i.host, i.rpyc_port, i.gui_port, i.vnc_port,
		       i.volume_name, i.is_primary, i.enabled, i.trading_mode, i.tz_offset_seconds, i.tz_dst_zone,
		       i.broker_login, i.broker_server, i.currency, i.balance, i.equity, i.margin_free, i.leverage,
		       i.day_start_equity, i.day_pnl, i.peak_equity, i.halted, i.halt_reason,
		       i.max_risk_pct, i.daily_dd_pct, i.kill_dd_pct, i.last_sync_at, i.last_error,
		       i.created_at, i.updated_at
		FROM mt5_instance_executions e
		JOIN mt5_instances i ON i.id = e.instance_id
		WHERE e.primary_ticket = $1 AND e.state = 'open' AND i.is_primary = FALSE`, primaryTicket)
	if err != nil {
		log.Printf("mt5instances: fanout modify query: %v", err)
		return
	}
	var targets []linkedExec
	for rows.Next() {
		var t linkedExec
		var ticketStr string
		if err := rows.Scan(
			&t.execID, &ticketStr, &t.symbol, &t.side, &t.openPrice, &t.curSL, &t.curTP,
			&t.inst.ID, &t.inst.Slug, &t.inst.Name, &t.inst.ContainerName, &t.inst.Host,
			&t.inst.RPyCPort, &t.inst.GUIPort, &t.inst.VNCPort,
			&t.inst.VolumeName, &t.inst.IsPrimary, &t.inst.Enabled, &t.inst.TradingMode,
			&t.inst.TZOffsetSeconds, &t.inst.TZDSTZone,
			&t.inst.BrokerLogin, &t.inst.BrokerServer, &t.inst.Currency,
			&t.inst.Balance, &t.inst.Equity, &t.inst.MarginFree, &t.inst.Leverage,
			&t.inst.DayStartEquity, &t.inst.DayPnL, &t.inst.PeakEquity,
			&t.inst.Halted, &t.inst.HaltReason,
			&t.inst.MaxRiskPct, &t.inst.DailyDDPct, &t.inst.KillDDPct,
			&t.inst.LastSyncAt, &t.inst.LastError,
			&t.inst.CreatedAt, &t.inst.UpdatedAt,
		); err != nil {
			continue
		}
		if tid, perr := strconv.ParseInt(ticketStr, 10, 64); perr == nil && tid > 0 {
			t.ticket = tid
			targets = append(targets, t)
		}
	}
	rows.Close()

	var wg sync.WaitGroup
	for _, target := range targets {
		wg.Add(1)
		go func(t linkedExec) {
			defer wg.Done()
			mctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
			defer cancel()
			client := s.ClientFor(t.inst)
			secSL, secTP := newSL, newTP
			if primaryOpen > 0 && t.openPrice > 0 {
				if newSL > 0 {
					secSL = t.openPrice + (newSL - primaryOpen)
				}
				if newTP > 0 {
					secTP = t.openPrice + (newTP - primaryOpen)
				}
			}
			res, err := client.Modify(mctx, t.ticket, secSL, secTP)
			if err != nil || res.Retcode != 10009 {
				msg := ""
				if err != nil {
					msg = err.Error()
				} else {
					msg = fmt.Sprintf("modify retcode %d (%s)", res.Retcode, res.Comment)
				}
				_, _ = s.pool.Exec(mctx, "UPDATE mt5_instances SET last_error = $1, updated_at = now() WHERE id = $2", msg, t.inst.ID)
				log.Printf("mt5instances: modify %s ticket %d failed: %s", t.inst.Slug, t.ticket, msg)
				return
			}
			_, _ = s.pool.Exec(mctx, "UPDATE mt5_instance_executions SET sl = $1, tp = $2 WHERE id = $3", secSL, secTP, t.execID)
		}(target)
	}
	wg.Wait()
}

// FanOutClose closes all linked open secondary executions when the primary
// position is closed.
func (s *Service) FanOutClose(ctx context.Context, primaryTicket string) {
	if s == nil || s.baseMarket == nil || strings.TrimSpace(primaryTicket) == "" {
		return
	}
	type linkedExec struct {
		execID int64
		inst   Instance
		ticket int64
	}
	rows, err := s.pool.Query(ctx, `
		SELECT e.id, e.ticket,
		       i.id, i.slug, i.name, i.container_name, i.host, i.rpyc_port, i.gui_port, i.vnc_port,
		       i.volume_name, i.is_primary, i.enabled, i.trading_mode, i.tz_offset_seconds, i.tz_dst_zone,
		       i.broker_login, i.broker_server, i.currency, i.balance, i.equity, i.margin_free, i.leverage,
		       i.day_start_equity, i.day_pnl, i.peak_equity, i.halted, i.halt_reason,
		       i.max_risk_pct, i.daily_dd_pct, i.kill_dd_pct, i.last_sync_at, i.last_error,
		       i.created_at, i.updated_at
		FROM mt5_instance_executions e
		JOIN mt5_instances i ON i.id = e.instance_id
		WHERE e.primary_ticket = $1 AND e.state = 'open' AND i.is_primary = FALSE`, primaryTicket)
	if err != nil {
		log.Printf("mt5instances: fanout close query: %v", err)
		return
	}
	var targets []linkedExec
	for rows.Next() {
		var t linkedExec
		var ticketStr string
		if err := rows.Scan(
			&t.execID, &ticketStr,
			&t.inst.ID, &t.inst.Slug, &t.inst.Name, &t.inst.ContainerName, &t.inst.Host,
			&t.inst.RPyCPort, &t.inst.GUIPort, &t.inst.VNCPort,
			&t.inst.VolumeName, &t.inst.IsPrimary, &t.inst.Enabled, &t.inst.TradingMode,
			&t.inst.TZOffsetSeconds, &t.inst.TZDSTZone,
			&t.inst.BrokerLogin, &t.inst.BrokerServer, &t.inst.Currency,
			&t.inst.Balance, &t.inst.Equity, &t.inst.MarginFree, &t.inst.Leverage,
			&t.inst.DayStartEquity, &t.inst.DayPnL, &t.inst.PeakEquity,
			&t.inst.Halted, &t.inst.HaltReason,
			&t.inst.MaxRiskPct, &t.inst.DailyDDPct, &t.inst.KillDDPct,
			&t.inst.LastSyncAt, &t.inst.LastError,
			&t.inst.CreatedAt, &t.inst.UpdatedAt,
		); err != nil {
			continue
		}
		if tid, perr := strconv.ParseInt(ticketStr, 10, 64); perr == nil && tid > 0 {
			t.ticket = tid
			targets = append(targets, t)
		}
	}
	rows.Close()

	var wg sync.WaitGroup
	for _, target := range targets {
		wg.Add(1)
		go func(t linkedExec) {
			defer wg.Done()
			cctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
			defer cancel()
			client := s.ClientFor(t.inst)
			price, err := client.Close(cctx, t.ticket)
			if err != nil {
				_, _ = s.pool.Exec(cctx, "UPDATE mt5_instances SET last_error = $1, updated_at = now() WHERE id = $2", err.Error(), t.inst.ID)
				log.Printf("mt5instances: close %s ticket %d failed: %v", t.inst.Slug, t.ticket, err)
				return
			}
			var profitPtr *float64
			if costs, cerr := client.PositionCosts(cctx, t.ticket, 7); cerr == nil && costs.HasExit {
				net := costs.Profit + costs.Commission + costs.Swap
				profitPtr = &net
				if costs.ExitPrice > 0 {
					price = costs.ExitPrice
				}
			}
			_, _ = s.pool.Exec(cctx, `
				UPDATE mt5_instance_executions
				SET state = 'closed', close_price = $1, profit = $2, closed_at = now()
				WHERE id = $3`, price, profitPtr, t.execID)
		}(target)
	}
	wg.Wait()
}

// FanOutCloseAll closes open positions on all secondary MT5 instances.
func (s *Service) FanOutCloseAll(ctx context.Context) map[string]string {
	if s == nil || s.baseMarket == nil {
		return nil
	}
	rows, err := s.pool.Query(ctx, "SELECT "+instanceColumns+" FROM mt5_instances WHERE is_primary = FALSE ORDER BY id ASC")
	if err != nil {
		return nil
	}
	var secondaries []Instance
	for rows.Next() {
		if inst, err := scanInstance(rows); err == nil {
			secondaries = append(secondaries, inst)
		}
	}
	rows.Close()

	errs := make(map[string]string)
	var mu sync.Mutex
	var wg sync.WaitGroup
	for _, inst := range secondaries {
		wg.Add(1)
		go func(target Instance) {
			defer wg.Done()
			cctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
			defer cancel()
			client := s.ClientFor(target)
			if err := account.CloseAll(cctx, client); err != nil {
				mu.Lock()
				errs[target.Slug] = err.Error()
				mu.Unlock()
				_, _ = s.pool.Exec(cctx, "UPDATE mt5_instances SET last_error = $1, updated_at = now() WHERE id = $2", err.Error(), target.ID)
				return
			}
			_, _ = s.pool.Exec(cctx, `
				UPDATE mt5_instance_executions
				SET state = 'closed', closed_at = now()
				WHERE instance_id = $1 AND state = 'open'`, target.ID)
		}(inst)
	}
	wg.Wait()
	return errs
}

func resolveInstanceSymbol(ctx context.Context, client *market.Client, instrument, primarySymbol string) (string, market.SymbolInfo, error) {
	if trimmed := strings.TrimSpace(primarySymbol); trimmed != "" {
		if info, err := client.Symbol(ctx, trimmed); err == nil && info.Name != "" {
			return info.Name, info, nil
		}
	}
	canon := strings.TrimSpace(instrument)
	if canon == "" {
		if inferred, ok := canonical.CanonicalOf(primarySymbol); ok {
			canon = inferred
		}
	}
	if canon == "" {
		return "", market.SymbolInfo{}, fmt.Errorf("symbol %q not found on broker and no canonical instrument available", primarySymbol)
	}
	catalog, err := client.Symbols(ctx)
	if err != nil {
		return "", market.SymbolInfo{}, fmt.Errorf("list broker symbols: %w", err)
	}
	matched, ok := canonical.MatchSymbol(canon, catalog)
	if !ok {
		return "", market.SymbolInfo{}, fmt.Errorf("canonical %s not available on broker", canon)
	}
	info, err := client.Symbol(ctx, matched)
	if err != nil {
		return "", market.SymbolInfo{}, fmt.Errorf("symbol info for %s: %w", matched, err)
	}
	return info.Name, info, nil
}

func adaptLevels(side string, primaryEntry, primarySL, primaryTP, liveEntry, tickSize float64, digits int) (float64, float64, error) {
	slDist := math.Abs(primaryEntry - primarySL)
	if slDist <= 0 {
		return 0, 0, errors.New("stop distance must be positive")
	}
	tpDist := 0.0
	if primaryTP > 0 {
		tpDist = math.Abs(primaryTP - primaryEntry)
	}
	var sl, tp float64
	if side == "buy" {
		sl = liveEntry - slDist
		if tpDist > 0 {
			tp = liveEntry + tpDist
		}
	} else {
		sl = liveEntry + slDist
		if tpDist > 0 {
			tp = liveEntry - tpDist
		}
	}
	if sl <= 0 {
		return 0, 0, errors.New("adapted stop loss must be positive")
	}
	sl = roundToTick(sl, tickSize, digits)
	if tp > 0 {
		tp = roundToTick(tp, tickSize, digits)
	}
	return sl, tp, nil
}

func roundToTick(price, tickSize float64, digits int) float64 {
	if tickSize > 0 {
		price = math.Round(price/tickSize) * tickSize
	}
	if digits >= 0 && digits <= 8 {
		factor := math.Pow10(digits)
		price = math.Round(price*factor) / factor
	}
	return price
}

func checkInstanceDrawdown(inst Instance, equity, dailyDDPct, killDDPct float64) string {
	if inst.PeakEquity > 0 && killDDPct > 0 {
		dd := (inst.PeakEquity - equity) / inst.PeakEquity * 100.0
		if dd >= killDDPct {
			return fmt.Sprintf("kill drawdown %.2f%% >= %.2f%%", dd, killDDPct)
		}
	}
	if inst.DayStartEquity > 0 && dailyDDPct > 0 {
		dd := (inst.DayStartEquity - equity) / inst.DayStartEquity * 100.0
		if dd >= dailyDDPct {
			return fmt.Sprintf("daily drawdown %.2f%% >= %.2f%%", dd, dailyDDPct)
		}
	}
	return ""
}
