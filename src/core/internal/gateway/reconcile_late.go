package gateway

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"

	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/trade"
)

const lateFillWindow = 30 * time.Minute

type intentPayloadRecord struct {
	WorkspaceID int64   `json:"workspace_id"`
	Symbol      string  `json:"symbol"`
	Side        string  `json:"side"`
	RiskPct     float64 `json:"risk_pct"`
	SL          float64 `json:"sl"`
	TP          float64 `json:"tp"`
}

func priceWithinTol(actual, expected float64) bool {
	if expected <= 0 {
		return true
	}
	if actual <= 0 {
		return false
	}
	tol := math.Max(0.05, math.Abs(expected)*1e-4)
	return math.Abs(actual-expected) <= tol
}

func positionSide(posType int) (string, bool) {
	switch posType {
	case 0:
		return "buy", true
	case 1:
		return "sell", true
	default:
		return "", false
	}
}

func symbolMatchesIntent(brokerSymbol, intentSymbol string) bool {
	b := strings.TrimSpace(brokerSymbol)
	i := strings.TrimSpace(intentSymbol)
	if b == "" || i == "" {
		return false
	}
	return strings.EqualFold(b, i) || sameCanonicalInstrument(b, i)
}

// ReconcileLateFill checks whether an untracked broker position uniquely
// matches a recent unknown/sent intent whose bridge submission timed out before
// the broker confirmed execution. On a unique match it records the fill and
// open position atomically and transitions the intent to filled. Ambiguous
// matches fail closed and return (false, nil).
func (g *Gateway) ReconcileLateFill(
	ctx context.Context,
	pos market.Position,
	symbolLookup func(context.Context, string) (market.SymbolInfo, error),
) (bool, error) {
	side, ok := positionSide(pos.Type)
	if !ok || pos.Ticket <= 0 || pos.Volume <= 0 || pos.PriceOpen <= 0 {
		return false, nil
	}
	ticketStr := strconv.FormatInt(pos.Ticket, 10)
	now := g.now().UTC()

	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var accID int64
	if err := tx.QueryRow(ctx, `SELECT id FROM accounts WHERE id = 1 FOR UPDATE`).Scan(&accID); err != nil {
		return false, err
	}

	var existing int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM positions WHERE ticket = $1`, ticketStr).Scan(&existing); err != nil {
		return false, err
	}
	if existing > 0 {
		return true, tx.Commit(ctx)
	}
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM fills WHERE ticket = $1`, ticketStr).Scan(&existing); err != nil {
		return false, err
	}
	if existing > 0 {
		return false, nil
	}

	type candidate struct {
		id          int64
		workspaceID int64
		payload     intentPayloadRecord
		createdAt   time.Time
	}
	rows, err := tx.Query(ctx, `
		SELECT id, workspace_id, payload, created_at
		FROM intents
		WHERE state IN ('unknown', 'sent')
		  AND created_at >= $1
		  AND created_at <= $2
		ORDER BY created_at DESC
		LIMIT 20`, now.Add(-lateFillWindow), now.Add(2*time.Minute))
	if err != nil {
		return false, err
	}
	var matches []candidate
	for rows.Next() {
		var c candidate
		var raw []byte
		if err := rows.Scan(&c.id, &c.workspaceID, &raw, &c.createdAt); err != nil {
			rows.Close()
			return false, err
		}
		if err := json.Unmarshal(raw, &c.payload); err != nil {
			continue
		}
		if !symbolMatchesIntent(pos.Symbol, c.payload.Symbol) {
			continue
		}
		if !strings.EqualFold(strings.TrimSpace(c.payload.Side), side) {
			continue
		}
		if !priceWithinTol(pos.SL, c.payload.SL) || !priceWithinTol(pos.TP, c.payload.TP) {
			continue
		}
		matches = append(matches, c)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return false, err
	}
	rows.Close()

	if len(matches) != 1 {
		return false, nil
	}
	match := matches[0]

	var intentFills int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM fills WHERE intent_id = $1`, match.id).Scan(&intentFills); err != nil {
		return false, err
	}
	if intentFills > 0 {
		return false, nil
	}

	contractSize, tickSize, tickValue := 1.0, 1.0, 1.0
	if symbolLookup != nil {
		if info, serr := symbolLookup(ctx, pos.Symbol); serr == nil {
			contractSize = normalize(info.ContractSize)
			tickSize = normalize(info.TickSize)
			tickValue = normalize(info.TickValue)
		}
	}

	sl := pos.SL
	if sl <= 0 {
		sl = match.payload.SL
	}
	tp := pos.TP
	if tp <= 0 {
		tp = match.payload.TP
	}
	openedAt := match.createdAt.UTC()
	if pos.OpenedAt != "" {
		if parsed, perr := time.Parse(time.RFC3339, pos.OpenedAt); perr == nil {
			openedAt = parsed.UTC()
		}
	}

	if _, err := tx.Exec(ctx, `
		UPDATE intents
		SET state = 'filled', reject_reason = '',
		    resolution_note = $2, resolved_at = now()
		WHERE id = $1`,
		match.id, fmt.Sprintf("auto-reconciled late broker fill ticket %s", ticketStr)); err != nil {
		return false, err
	}
	if _, err := tx.Exec(ctx, `
		INSERT INTO fills (intent_id, ticket, price, volume)
		VALUES ($1, $2, $3, $4)
		ON CONFLICT DO NOTHING`,
		match.id, ticketStr, pos.PriceOpen, pos.Volume); err != nil {
		return false, err
	}
	if _, err := tx.Exec(ctx, `
		INSERT INTO positions (workspace_id, ticket, symbol, side, volume, open_price, sl, initial_sl, tp, contract_size, tick_size, tick_value, opened_at)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $7, $8, $9, $10, $11, $12)
		ON CONFLICT (ticket) DO NOTHING`,
		match.workspaceID, ticketStr, pos.Symbol, side, pos.Volume, pos.PriceOpen,
		sl, tp, contractSize, tickSize, tickValue, openedAt); err != nil {
		return false, err
	}
	_, _ = tx.Exec(ctx, `
		UPDATE copilot_signals
		SET status = 'acknowledged', decided_at = now()
		WHERE workspace_id = $1 AND side = $2 AND status = 'pending'
		  AND created_at >= $3`,
		match.workspaceID, side, match.createdAt.Add(-5*time.Minute))

	if err := tx.Commit(ctx); err != nil {
		return false, err
	}

	nctx, ncancel := notifyCtx(ctx)
	defer ncancel()
	g.notifyIfFullMode(
		nctx, match.workspaceID, "trade_executed",
		fmt.Sprintf("[TRADE EXECUTED (LATE RECONCILED)] %s %s %.4g lot @ %.5f | SL %.5f | TP %.5f | ticket %s",
			strings.ToUpper(side), pos.Symbol, pos.Volume, pos.PriceOpen, sl, tp, ticketStr),
		map[string]any{
			"workspace_id": match.workspaceID, "symbol": pos.Symbol, "side": side,
			"volume": pos.Volume, "price": pos.PriceOpen, "sl": sl, "tp": tp,
			"ticket": ticketStr, "reconciled_late": true,
		},
	)
	return true, nil
}

// ReconciledClosedTrade carries broker-verified entry and exit facts for an
// unknown intent whose order filled late and was already closed at the broker.
type ReconciledClosedTrade struct {
	Ticket       string
	Symbol       string
	Side         string
	Volume       float64
	OpenPrice    float64
	ClosePrice   float64
	InitialSL    float64
	TickSize     float64
	TickValue    float64
	Profit       float64
	Commission   float64
	Swap         float64
	OpenedAt     time.Time
	ClosedAt     time.Time
	ExitReason   string
}

// ResolveUnknownIntentAsFilledClosed reconciles an unknown intent that filled
// and already closed at the broker. It records the fill and trade atomically
// and transitions the intent to filled so workspace operations are unblocked.
func (g *Gateway) ResolveUnknownIntentAsFilledClosed(
	ctx context.Context,
	id int64,
	note string,
	closed ReconciledClosedTrade,
) (CloseResult, error) {
	note = strings.TrimSpace(note)
	if note == "" {
		return CloseResult{}, fmt.Errorf("%w: resolution note is required", ErrInvalidRequest)
	}
	if strings.TrimSpace(closed.Ticket) == "" || closed.Volume <= 0 || closed.OpenPrice <= 0 || closed.ClosePrice <= 0 {
		return CloseResult{}, fmt.Errorf("%w: broker fill/exit facts are required", ErrInvalidRequest)
	}
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return CloseResult{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var workspaceID int64
	var state string
	if err := tx.QueryRow(ctx, `SELECT workspace_id, state FROM intents WHERE id = $1 FOR UPDATE`, id).
		Scan(&workspaceID, &state); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return CloseResult{}, ErrNotFound
		}
		return CloseResult{}, err
	}
	if state != "unknown" && state != "proposed" && state != "sent" {
		return CloseResult{}, fmt.Errorf("%w: %s", ErrIntentNotUnknown, state)
	}
	var openPositions int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&openPositions); err != nil {
		return CloseResult{}, err
	}
	if openPositions > 0 {
		return CloseResult{}, fmt.Errorf("%w: account has %d open position(s) in ledger; resolve-unknown requires flat ledger", ErrNotFlat, openPositions)
	}
	var fills int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM fills WHERE intent_id = $1`, id).Scan(&fills); err != nil {
		return CloseResult{}, err
	}
	if fills > 0 {
		return CloseResult{}, fmt.Errorf("%w: intent already has fills", ErrNotFlat)
	}

	exitReason := strings.TrimSpace(closed.ExitReason)
	if exitReason == "" {
		exitReason = "reconciled-late-fill"
	}
	pnl, r := trade.ComputeNet(
		closed.Side, closed.OpenPrice, closed.ClosePrice, closed.InitialSL,
		closed.Volume, normalize(closed.TickSize), normalize(closed.TickValue),
		closed.Profit, closed.Commission, closed.Swap, true,
	)

	if _, err := tx.Exec(ctx, `
		UPDATE intents
		SET state = 'filled', reject_reason = '', resolution_note = $2, resolved_at = now()
		WHERE id = $1`, id, note); err != nil {
		return CloseResult{}, err
	}
	if _, err := tx.Exec(ctx, `
		INSERT INTO fills (intent_id, ticket, price, volume, commission, swap)
		VALUES ($1, $2, $3, $4, $5, $6)
		ON CONFLICT DO NOTHING`,
		id, closed.Ticket, closed.OpenPrice, closed.Volume, closed.Commission, closed.Swap); err != nil {
		return CloseResult{}, err
	}
	openedAt := closed.OpenedAt.UTC()
	if openedAt.IsZero() {
		openedAt = g.now().UTC()
	}
	closedAt := closed.ClosedAt.UTC()
	if closedAt.IsZero() {
		closedAt = g.now().UTC()
	}
	tag, err := tx.Exec(ctx, `
		INSERT INTO trades (workspace_id, ticket, symbol, side, volume, open_price, close_price, pnl, r_multiple, exit_reason, commission, swap, opened_at, closed_at)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
		ON CONFLICT (ticket) DO NOTHING`,
		workspaceID, closed.Ticket, closed.Symbol, closed.Side, closed.Volume,
		closed.OpenPrice, closed.ClosePrice, pnl, r, exitReason,
		closed.Commission, closed.Swap, openedAt, closedAt)
	if err != nil {
		return CloseResult{}, err
	}
	if tag.RowsAffected() > 0 {
		var dayStartAt *time.Time
		if err := tx.QueryRow(ctx, `SELECT day_start_at FROM accounts WHERE id = 1`).Scan(&dayStartAt); err == nil {
			if dayStartAt == nil || !closedAt.Before(dayStartAt.UTC()) {
				if _, err := tx.Exec(ctx, `UPDATE accounts SET day_pnl = day_pnl + $1 WHERE id = 1`, pnl); err != nil {
					return CloseResult{}, err
				}
			}
		}
	}
	if err := tx.Commit(ctx); err != nil {
		return CloseResult{}, err
	}
	return CloseResult{Ticket: closed.Ticket, PnL: pnl, R: r, Reason: exitReason}, nil
}
