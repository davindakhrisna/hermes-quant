package gateway

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/account"
	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/canonical"
	"hermes-quant/core/internal/gate"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/risk"
	"hermes-quant/core/internal/trade"
)

var (
	ErrNotFound         = errors.New("gateway: not found")
	ErrNoLiveWorkspace  = errors.New("gateway: no live workspace")
	ErrWorkspaceNotLive = errors.New("gateway: workspace is not the live one")
	ErrNotFlat          = errors.New("gateway: workspace has open positions")
	ErrIntentConflict   = errors.New("gateway: idempotency key reused with a different payload")
	ErrDuplicateConfig  = errors.New("gateway: a workspace with this config already exists")
	ErrWorkspaceStatus  = errors.New("gateway: workspace status does not allow this action")
	ErrGateNotPassed    = errors.New("gateway: workspace gate is not passed")
	ErrIntentNotUnknown = errors.New("gateway: intent state is not unknown")
	ErrInvalidConfig    = errors.New("gateway: invalid workspace config")
	ErrInvalidRequest   = errors.New("gateway: invalid request")
)

const brokerCallTimeout = 30 * time.Second

var postFillDBTimeout = 10 * time.Second

// ResolveUnknownIntent is an explicit human-confirmed reconciliation for an
// intent whose broker call timed out. It only clears intents with no fills and
// requires a note for auditability.
func (g *Gateway) ResolveUnknownIntent(ctx context.Context, id int64, note string) error {
	note = strings.TrimSpace(note)
	if note == "" {
		return fmt.Errorf("%w: resolution note is required", ErrInvalidRequest)
	}
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	var state string
	if err := tx.QueryRow(ctx, `SELECT state FROM intents WHERE id = $1 FOR UPDATE`, id).Scan(&state); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrNotFound
		}
		return err
	}
	if state != "unknown" && state != "proposed" && state != "sent" {
		return fmt.Errorf("%w: %s", ErrIntentNotUnknown, state)
	}
	var openPositions int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&openPositions); err != nil {
		return err
	}
	if openPositions > 0 {
		return fmt.Errorf("%w: account has %d open position(s) in ledger; resolve-unknown requires flat ledger", ErrNotFlat, openPositions)
	}
	var fills int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM fills WHERE intent_id = $1`, id).Scan(&fills); err != nil {
		return err
	}
	if fills > 0 {
		return fmt.Errorf("%w: intent has fills; manual reconciliation required", ErrNotFlat)
	}
	if _, err := tx.Exec(ctx, `
		UPDATE intents
		SET state = 'rejected', resolution_note = $2, reject_reason = $2, resolved_at = now()
		WHERE id = $1`, id, note); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

// GateTargetTrades is the sample window from the evaluation gate.
const GateTargetTrades = 200

type WorkspaceConfig struct {
	Instrument      string         `json:"instrument"`
	BrokerSymbol    string         `json:"broker_symbol"`
	Timeframe       string         `json:"timeframe"`
	SessionStartUTC string         `json:"session_start_utc"`
	SessionEndUTC   string         `json:"session_end_utc"`
	TargetWR        float64        `json:"target_wr"`
	TargetRR        float64        `json:"target_rr"`
	DailyDDPct      float64        `json:"daily_dd_pct"`
	StrategyFamily  string         `json:"strategy_family"`
	Params          map[string]any `json:"params,omitempty"`
}

const (
	maxParamsBytes = 16 * 1024
	maxParamsDepth = 4
	maxParamsKeys  = 48
	maxParamsArray = 32
	maxParamNum    = 100000.0
)

func validateParamValue(key string, value any, depth int) error {
	if depth > maxParamsDepth {
		return fmt.Errorf("gateway: strategy parameter %q exceeds max nesting depth", key)
	}
	switch v := value.(type) {
	case nil, bool:
		return nil
	case float64:
		if math.IsNaN(v) || math.IsInf(v, 0) || v < -maxParamNum || v > maxParamNum {
			return fmt.Errorf("gateway: invalid numeric strategy parameter %q", key)
		}
		return nil
	case int:
		if float64(v) < -maxParamNum || float64(v) > maxParamNum {
			return fmt.Errorf("gateway: invalid numeric strategy parameter %q", key)
		}
		return nil
	case int64:
		if float64(v) < -maxParamNum || float64(v) > maxParamNum {
			return fmt.Errorf("gateway: invalid numeric strategy parameter %q", key)
		}
		return nil
	case string:
		if len(v) > 128 {
			return fmt.Errorf("gateway: string strategy parameter %q too long", key)
		}
		return nil
	case []any:
		if len(v) > maxParamsArray {
			return fmt.Errorf("gateway: array strategy parameter %q too long", key)
		}
		for _, elem := range v {
			if err := validateParamValue(key, elem, depth+1); err != nil {
				return err
			}
		}
		return nil
	case []string:
		if len(v) > maxParamsArray {
			return fmt.Errorf("gateway: array strategy parameter %q too long", key)
		}
		for _, elem := range v {
			if len(elem) > 128 {
				return fmt.Errorf("gateway: string element in %q too long", key)
			}
		}
		return nil
	case map[string]any:
		return validateParamsMap(v, depth+1)
	default:
		return fmt.Errorf("gateway: unsupported strategy parameter type for %q", key)
	}
}

func validateParamsMap(params map[string]any, depth int) error {
	if depth >= maxParamsDepth {
		return errors.New("gateway: strategy params exceed max nesting depth")
	}
	if len(params) > maxParamsKeys {
		return errors.New("gateway: strategy params exceed max key count")
	}
	for key, value := range params {
		if key == "" || len(key) > 64 {
			return fmt.Errorf("gateway: invalid strategy parameter key %q", key)
		}
		if err := validateParamValue(key, value, depth); err != nil {
			return err
		}
	}
	return nil
}

// Validate is the deterministic half of the WR x RR consistency checker.
func (c WorkspaceConfig) Validate() error {
	if c.Instrument == "" || c.BrokerSymbol == "" {
		return errors.New("gateway: instrument and broker_symbol are required")
	}
	switch c.Timeframe {
	case "M1", "M5", "M15", "M30", "H1", "H4", "D1":
	default:
		return fmt.Errorf("gateway: unsupported timeframe %q", c.Timeframe)
	}
	if _, err := parseClock(c.SessionStartUTC); err != nil {
		return err
	}
	if _, err := parseClock(c.SessionEndUTC); err != nil {
		return err
	}
	if c.TargetWR <= 0 || c.TargetWR > 100 {
		return errors.New("gateway: target_wr must be in (0, 100]")
	}
	if c.TargetRR <= 0 {
		return errors.New("gateway: target_rr must be > 0")
	}
	switch c.StrategyFamily {
	case "donchian-breakout", "mean-reversion", "scalp-momentum", "dv-zscore-regime", "htf-trend-pullback", "technical-basic", "weekly-sniper", "session-vwap":
	default:
		return fmt.Errorf("gateway: unknown strategy_family %q", c.StrategyFamily)
	}
	if c.TargetRR < 0.7 {
		return errors.New("gateway: target_rr below 0.7 is structurally unprofitable after spread")
	}
	if c.DailyDDPct < 0 || c.DailyDDPct > 100 {
		return errors.New("gateway: daily_dd_pct must be in (0, 100]")
	}
	breakeven := 100 / (1 + c.TargetRR)
	if c.TargetWR < breakeven {
		return fmt.Errorf("gateway: target_wr %.1f%% is below break-even %.1f%% at R:%.2f", c.TargetWR, breakeven, c.TargetRR)
	}
	if err := validateParamsMap(c.Params, 0); err != nil {
		return err
	}
	if _, err := maxTradesPerDayFromParams(c.Params); err != nil {
		return err
	}
	if len(c.Params) > 0 {
		encoded, err := json.Marshal(c.Params)
		if err != nil {
			return fmt.Errorf("gateway: invalid strategy params: %w", err)
		}
		if len(encoded) > maxParamsBytes {
			return fmt.Errorf("gateway: strategy params exceed %d bytes", maxParamsBytes)
		}
	}
	if c.TargetWR >= 65 && c.TargetRR >= 1.5 {
		// Implausible, not impossible: callers may still choose it explicitly.
		return nil
	}
	return nil
}

// maxTradesPerDayFromParams validates the per-workspace daily entry cap from
// StrategySpec params (top-level, entry, or execution section). Zero means
// unlimited; malformed or out-of-range values fail closed.
func maxTradesPerDayFromParams(params map[string]any) (int, error) {
	if len(params) == 0 {
		return 0, nil
	}
	var raw any
	found := false
	for _, key := range []string{"max_trades_per_day"} {
		if value, ok := params[key]; ok {
			raw, found = value, true
			break
		}
	}
	if !found {
		for _, section := range []string{"entry", "execution"} {
			sub, ok := params[section].(map[string]any)
			if !ok {
				continue
			}
			if value, exists := sub["max_trades_per_day"]; exists {
				raw, found = value, true
				break
			}
		}
	}
	if !found || raw == nil {
		return 0, nil
	}
	var value float64
	switch typed := raw.(type) {
	case float64:
		value = typed
	case int:
		value = float64(typed)
	case int64:
		value = float64(typed)
	case json.Number:
		parsed, err := typed.Float64()
		if err != nil {
			return 0, errors.New("gateway: max_trades_per_day must be an integer 0..20")
		}
		value = parsed
	default:
		return 0, errors.New("gateway: max_trades_per_day must be an integer 0..20")
	}
	if math.IsNaN(value) || math.IsInf(value, 0) || value != math.Trunc(value) || value < 0 || value > 20 {
		return 0, errors.New("gateway: max_trades_per_day must be an integer 0..20")
	}
	return int(value), nil
}

func (c WorkspaceConfig) Hash() (string, error) {
	b, err := json.Marshal(c)
	if err != nil {
		return "", fmt.Errorf("gateway: hash config: %w", err)
	}
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:]), nil
}

type IntentRequest struct {
	WorkspaceID      int64   `json:"workspace_id"`
	IdemKey          string  `json:"idem_key"`
	Symbol           string  `json:"symbol"`
	Side             string  `json:"side"`
	Volume           float64 `json:"volume"`
	RiskPct          float64 `json:"risk_pct"`
	EffectiveRiskPct float64 `json:"-"`
	RequiredMargin   float64 `json:"-"`
	MarginFree       float64 `json:"-"`
	SL               float64 `json:"sl"`
	TP               float64 `json:"tp"`
	ContractSize     float64 `json:"contract_size"`
	TickSize         float64 `json:"tick_size"`
	TickValue        float64 `json:"tick_value"`
}

type IntentResult struct {
	IntentID int64   `json:"intent_id"`
	State    string  `json:"state"`
	Reason   string  `json:"reason,omitempty"`
	Ticket   string  `json:"ticket,omitempty"`
	Price    float64 `json:"price,omitempty"`
}

type StateView struct {
	Halted          bool    `json:"halted"`
	AllowLive       bool    `json:"allow_live"`
	LiveWorkspaceID int64   `json:"live_workspace_id"`
	Equity          float64 `json:"equity"`
	DayPnL          float64 `json:"day_pnl"`
	OpenPositions   int     `json:"open_positions"`
	Trades          int     `json:"trades"`
	GateTarget      int     `json:"gate_target"`
	BootstrapReady  bool    `json:"bootstrap_ready"`
	Paused          bool    `json:"paused"`
	PauseReason     string  `json:"pause_reason,omitempty"`
}

type PnlView struct {
	Trades     int     `json:"trades"`
	Volume     float64 `json:"volume"`
	Commission float64 `json:"commission"`
	Swap       float64 `json:"swap"`
}

type FillEvent struct {
	IntentID    int64
	Ticket      string
	IdemKey     string
	WorkspaceID int64
	Instrument  string
	Symbol      string
	Side        string
	EntryPrice  float64
	SL          float64
	TP          float64
}

type Gateway struct {
	pool                *pgxpool.Pool
	broker              broker.Broker
	now                 func() time.Time
	symbolResolver      func(context.Context, canonical.Querier, string, string) string
	brokerOpenPositions func(context.Context) (int, error)
	positionCosts       func(context.Context, int64, int) (market.PositionCosts, error)
	onFill              func(context.Context, FillEvent)
}

func New(pool *pgxpool.Pool, b broker.Broker) *Gateway {
	return &Gateway{pool: pool, broker: b, now: time.Now}
}

func (g *Gateway) SetOnFill(fn func(context.Context, FillEvent)) {
	g.onFill = fn
}

// SetSymbolResolver wires the same broker-selectable symbol precedence used by
// API/recorder into gateway sizing, activation and execution paths.
func (g *Gateway) SetSymbolResolver(fn func(context.Context, canonical.Querier, string, string) string) {
	g.symbolResolver = fn
}

// SetBrokerPositionCounter lets the gateway fail closed on broker positions
// that local ledger checks cannot see.
func (g *Gateway) SetBrokerPositionCounter(fn func(context.Context) (int, error)) {
	g.brokerOpenPositions = fn
}

// SetPositionCosts wires broker deal-cost lookup for emergency flattens.
func (g *Gateway) SetPositionCosts(fn func(context.Context, int64, int) (market.PositionCosts, error)) {
	g.positionCosts = fn
}

func (g *Gateway) resolveWorkspaceSymbol(ctx context.Context, q canonical.Querier, instrument, stored string) string {
	if g.symbolResolver != nil {
		if symbol := strings.TrimSpace(g.symbolResolver(ctx, q, instrument, stored)); symbol != "" {
			return symbol
		}
	}
	return canonical.WorkspaceBrokerSymbol(ctx, q, instrument, stored)
}

func (g *Gateway) brokerPositionCount(ctx context.Context) (int, error) {
	if g.brokerOpenPositions == nil {
		return 0, nil
	}
	return g.brokerOpenPositions(ctx)
}

// SeedAccount makes the single account row idempotent.

func sameCanonicalInstrument(a, b string) bool {
	ca, okA := canonical.CanonicalOf(a)
	cb, okB := canonical.CanonicalOf(b)
	return okA && okB && ca == cb
}

func (g *Gateway) SeedAccount(ctx context.Context, equity float64, mode string) error {
	if mode != "hedging" && mode != "netting" {
		return fmt.Errorf("gateway: account mode %q must be hedging or netting", mode)
	}
	_, err := g.pool.Exec(ctx, `
		INSERT INTO accounts (id, broker, mode, currency, equity)
		VALUES (1, 'exness', $1, 'USD', $2)
		ON CONFLICT (id) DO NOTHING`, mode, equity)
	if err != nil {
		return fmt.Errorf("gateway: seed account: %w", err)
	}
	_, err = g.pool.Exec(ctx, `
		INSERT INTO account_guardrails (account_id, allow_live) VALUES (1, false)
		ON CONFLICT (account_id) DO NOTHING`)
	if err != nil {
		return fmt.Errorf("gateway: seed guardrails: %w", err)
	}
	return nil
}

func (g *Gateway) CreateWorkspace(ctx context.Context, name string, cfg WorkspaceConfig, createdBy string) (int64, error) {
	return g.createWorkspace(ctx, name, cfg, createdBy, nil)
}

// CloneWorkspace copies an immutable archived or draft config into a fresh
// draft workspace with lineage and a new zero-sample forward test.
func (g *Gateway) CloneWorkspace(ctx context.Context, sourceID int64, name, createdBy string) (int64, error) {
	var instrument, symbol, timeframe, start, end, family string
	var targetWR, targetRR, dailyDD float64
	var params []byte
	err := g.pool.QueryRow(ctx, `
		SELECT instrument, broker_symbol, timeframe, session_start_utc, session_end_utc,
		       target_wr, target_rr, daily_dd_pct, strategy_family, params
		FROM workspace_configs WHERE workspace_id = $1`, sourceID).
		Scan(&instrument, &symbol, &timeframe, &start, &end, &targetWR, &targetRR, &dailyDD, &family, &params)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return 0, ErrNotFound
		}
		return 0, err
	}
	parsed := map[string]any{}
	if len(params) > 0 {
		if err := json.Unmarshal(params, &parsed); err != nil {
			return 0, err
		}
	}
	if name == "" {
		name = fmt.Sprintf("clone-%d", sourceID)
	}
	cfg := WorkspaceConfig{
		Instrument: instrument, BrokerSymbol: symbol, Timeframe: timeframe,
		SessionStartUTC: start, SessionEndUTC: end, TargetWR: targetWR,
		TargetRR: targetRR, DailyDDPct: dailyDD, StrategyFamily: family, Params: parsed,
	}
	return g.createWorkspace(ctx, name, cfg, createdBy, &sourceID)
}

func (g *Gateway) createWorkspace(ctx context.Context, name string, cfg WorkspaceConfig, createdBy string, cloneOf *int64) (int64, error) {
	if name == "" || createdBy == "" {
		return 0, fmt.Errorf("%w: name and created_by are required", ErrInvalidRequest)
	}
	cfg.BrokerSymbol = g.resolveWorkspaceSymbol(ctx, g.pool, cfg.Instrument, cfg.BrokerSymbol)
	if err := cfg.Validate(); err != nil {
		return 0, fmt.Errorf("%w: %v", ErrInvalidConfig, err)
	}
	if cfg.DailyDDPct == 0 {
		cfg.DailyDDPct = 20
	}
	var ceiling float64
	if err := g.pool.QueryRow(ctx, `SELECT daily_dd_pct FROM account_guardrails WHERE account_id = 1`).Scan(&ceiling); err != nil {
		return 0, fmt.Errorf("gateway: load daily drawdown ceiling: %w", err)
	}
	if ceiling > 0 && cfg.DailyDDPct > ceiling {
		return 0, fmt.Errorf("%w: daily_dd_pct %.2f%% exceeds the account ceiling %.2f%%", ErrInvalidConfig, cfg.DailyDDPct, ceiling)
	}
	if cfg.Params == nil {
		cfg.Params = map[string]any{}
	}
	paramsJSON, err := json.Marshal(cfg.Params)
	if err != nil {
		return 0, err
	}
	hash, err := cfg.Hash()
	if err != nil {
		return 0, err
	}
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var id int64
	err = tx.QueryRow(ctx, `
		INSERT INTO workspaces (name, status, config_hash, created_by, clone_of, instrument)
		VALUES ($1, 'draft', $2, $3, $4, $5) RETURNING id`,
		name, hash, createdBy, cloneOf, cfg.Instrument).Scan(&id)
	if err != nil {
		if isUniqueViolation(err) {
			return 0, ErrDuplicateConfig
		}
		return 0, err
	}
	_, err = tx.Exec(ctx, `
		INSERT INTO workspace_configs
			(workspace_id, instrument, broker_symbol, timeframe, session_start_utc,
			 session_end_utc, target_wr, target_rr, daily_dd_pct, strategy_family, params)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)`,
		id, cfg.Instrument, cfg.BrokerSymbol, cfg.Timeframe, cfg.SessionStartUTC,
		cfg.SessionEndUTC, cfg.TargetWR, cfg.TargetRR, cfg.DailyDDPct, cfg.StrategyFamily, paramsJSON)
	if err != nil {
		return 0, err
	}
	now := g.now().UTC()
	if _, err := prepareReplayTestTx(ctx, tx, id, cfg.BrokerSymbol, cfg.Timeframe, now); err != nil {
		return 0, err
	}
	if err := tx.Commit(ctx); err != nil {
		return 0, err
	}
	return id, nil
}

// Activate promotes a workspace to live. The database index is the last line of
// defence; this transaction is the first.
func (g *Gateway) Activate(ctx context.Context, id int64) error {
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var status, instrument string
	if err := tx.QueryRow(ctx, `SELECT status, instrument FROM workspaces WHERE id = $1 FOR UPDATE`, id).Scan(&status, &instrument); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrNotFound
		}
		return err
	}
	switch status {
	case "live":
		return nil
	case "draft", "paper":
	default:
		return ErrWorkspaceStatus
	}
	gateResult, err := EvaluateWorkspaceGateTx(ctx, tx, id)
	if err != nil {
		return err
	}
	if !gateResult.Verdict.Pass {
		return ErrGateNotPassed
	}

	// Lock the currently live workspace (if any) BEFORE checking positions so a
	// concurrent PlaceIntent cannot open a fill while we promote another workspace.
	var currentLiveID int64
	if err := tx.QueryRow(ctx, `SELECT id FROM workspaces WHERE status = 'live' FOR UPDATE`).Scan(&currentLiveID); err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return err
	}
	// Switching/promoting requires the entire account to be flat (Hard Invariant #1).
	var openTotal int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&openTotal); err != nil {
		return err
	}
	var pendingTotal int
	if err := tx.QueryRow(ctx, `
		SELECT count(*) FROM intents WHERE state IN ('proposed', 'sent', 'unknown')`).Scan(&pendingTotal); err != nil {
		return err
	}
	if openTotal > 0 || pendingTotal > 0 {
		return ErrNotFlat
	}
	brokerOpen, err := g.brokerPositionCount(ctx)
	if err != nil {
		return fmt.Errorf("gateway: verify broker flatness: %w", err)
	}
	if brokerOpen > 0 {
		return ErrNotFlat
	}
	now := g.now().UTC()
	if currentLiveID != 0 && currentLiveID != id {
		var oldInstrument string
		if err := tx.QueryRow(ctx, `SELECT instrument FROM workspaces WHERE id = $1`, currentLiveID).Scan(&oldInstrument); err != nil {
			return err
		}
		var targetInstrument string
		if err := tx.QueryRow(ctx, `SELECT c.instrument FROM workspace_configs c WHERE c.workspace_id = $1`, id).Scan(&targetInstrument); err != nil {
			return err
		}
		if oldInstrument == targetInstrument {
			if err := archiveWorkspaceTx(ctx, tx, currentLiveID, now); err != nil {
				return err
			}
		} else if _, err := tx.Exec(ctx, `
			UPDATE workspaces SET status = 'paper' WHERE id = $1`, currentLiveID); err != nil {
			return err
		}
	}
	if status == "draft" {
		var oldSlot int64
		err := tx.QueryRow(ctx, `
			SELECT id FROM workspaces
			WHERE instrument = $1 AND status = 'paper' AND id <> $2
			FOR UPDATE`, instrument, id).Scan(&oldSlot)
		if err == nil {
			if err := archiveWorkspaceTx(ctx, tx, oldSlot, now); err != nil {
				return err
			}
		} else if !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
	}
	if _, err := tx.Exec(ctx, `
		UPDATE workspaces
		SET status = 'live', paused_at = NULL, pause_reason = '', archived_at = NULL,
		    live_activated_at = COALESCE(live_activated_at, $2)
		WHERE id = $1`, id, now); err != nil {
		if isUniqueViolation(err) {
			return ErrWorkspaceNotLive
		}
		return err
	}
	var cfgInstrument, cfgSymbol, cfgTimeframe string
	if err := tx.QueryRow(ctx, `
		SELECT instrument, broker_symbol, timeframe FROM workspace_configs WHERE workspace_id = $1`, id).
		Scan(&cfgInstrument, &cfgSymbol, &cfgTimeframe); err != nil {
		return err
	}
	effectiveSymbol := g.resolveWorkspaceSymbol(ctx, tx, cfgInstrument, cfgSymbol)
	if err := startPaperTrackTx(ctx, tx, id, effectiveSymbol, cfgTimeframe, now); err != nil {
		return err
	}
	// Manual activation burns any unfinished historical window permanently.
	if _, err := tx.Exec(ctx, `
		UPDATE replay_cursors rc
		SET replay_cursor_ts = GREATEST(rc.replay_cursor_ts, COALESCE(rt.last_bar_ts, rc.replay_cursor_ts)),
		    active_replay_test_id = NULL, updated_at = $2
		FROM replay_tests rt
		WHERE rt.workspace_id = $1 AND rt.status = 'running'
		  AND rc.active_replay_test_id = rt.id`, id, now); err != nil {
		return err
	}
	if _, err := tx.Exec(ctx, `
		UPDATE replay_tests
		SET status = 'cancelled', finished_at = $2, error = 'manual_activation_override'
		WHERE workspace_id = $1 AND status = 'running'`, id, now); err != nil {
		return err
	}
	if err := pruneArchivedTx(ctx, tx); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

func (g *Gateway) PlaceIntent(ctx context.Context, req IntentRequest) (IntentResult, error) {
	if req.IdemKey == "" {
		return IntentResult{}, fmt.Errorf("%w: idem_key is required", ErrInvalidRequest)
	}
	if req.Symbol == "" || (req.Side != "buy" && req.Side != "sell") || req.Volume <= 0 {
		return IntentResult{}, fmt.Errorf("%w: symbol, side and volume are required", ErrInvalidRequest)
	}

	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return IntentResult{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var liveID int64
	var livePausedAt *time.Time
	if err := tx.QueryRow(ctx, `SELECT id, paused_at FROM workspaces WHERE status = 'live' FOR UPDATE`).
		Scan(&liveID, &livePausedAt); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return IntentResult{}, ErrNoLiveWorkspace
		}
		return IntentResult{}, err
	}
	if req.WorkspaceID != liveID {
		return IntentResult{}, ErrWorkspaceNotLive
	}

	// Identity excludes the derived volume and symbol facts: the control plane
	// computes those, so two callers asking for the same risk are the same intent.
	payload, err := json.Marshal(struct {
		WorkspaceID int64   `json:"workspace_id"`
		Symbol      string  `json:"symbol"`
		Side        string  `json:"side"`
		RiskPct     float64 `json:"risk_pct"`
		SL          float64 `json:"sl"`
		TP          float64 `json:"tp"`
	}{req.WorkspaceID, req.Symbol, req.Side, req.RiskPct, req.SL, req.TP})
	if err != nil {
		return IntentResult{}, err
	}

	var intentID int64
	err = tx.QueryRow(ctx, `
		INSERT INTO intents (workspace_id, idem_key, state, payload)
		VALUES ($1, $2, 'proposed', $3)
		ON CONFLICT (idem_key) DO NOTHING
		RETURNING id`, req.WorkspaceID, req.IdemKey, payload).Scan(&intentID)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			// Existing key: same payload returns the recorded result, a different
			// payload is a conflict. Never a second order.
			var storedPayload []byte
			var state, rejectReason string
			if err := tx.QueryRow(ctx, `
				SELECT id, payload, state, reject_reason FROM intents WHERE idem_key = $1`, req.IdemKey).
				Scan(&intentID, &storedPayload, &state, &rejectReason); err != nil {
				return IntentResult{}, err
			}
			if !samePayload(storedPayload, payload) {
				return IntentResult{}, ErrIntentConflict
			}
			return IntentResult{IntentID: intentID, State: state, Reason: rejectReason}, nil
		}
		return IntentResult{}, err
	}

	reject := func(reason string) (IntentResult, error) {
		if _, err := tx.Exec(ctx, `
			UPDATE intents SET state = 'rejected', reject_reason = $2 WHERE id = $1`,
			intentID, reason); err != nil {
			return IntentResult{}, err
		}
		_, _ = tx.Exec(ctx, `
			UPDATE copilot_signals
			SET status = 'dismissed', decided_at = now()
			WHERE workspace_id = $1 AND side = $2 AND status = 'pending'
			  AND created_at >= now() - interval '5 minutes'`,
			req.WorkspaceID, req.Side)
		if err := tx.Commit(ctx); err != nil {
			return IntentResult{}, err
		}
		return IntentResult{IntentID: intentID, State: "rejected", Reason: reason}, nil
	}

	cfg, limits, equity, dayPnL, open, consecLosses, halted, allowLive, err := g.loadContext(ctx, tx, req.WorkspaceID, intentID)
	if err != nil {
		return IntentResult{}, err
	}
	if livePausedAt != nil {
		return reject("workspace:paused")
	}
	if halted {
		return reject("account:halted")
	}
	// Execution is always real (demo or live account); the account-level switch
	// decides whether an order is allowed to reach the broker at all.
	if !allowLive {
		return reject("live trading disabled (enable it in the dashboard)")
	}
	if req.Symbol != cfg.BrokerSymbol && !sameCanonicalInstrument(req.Symbol, cfg.BrokerSymbol) {
		return reject(fmt.Sprintf("symbol:mismatch %q != workspace %q", req.Symbol, cfg.BrokerSymbol))
	}

	session, err := buildSession(cfg, g.now())
	if err != nil {
		return reject(fmt.Sprintf("session:invalid-config %v", err))
	}
	tradesToday := 0
	if limits.MaxTradesPerDay > 0 {
		since := account.TradingDayStart(cfg.SessionStartUTC, g.now())
		if err := tx.QueryRow(ctx, `
			SELECT count(*) FROM intents
			WHERE workspace_id = $1 AND id <> $2 AND created_at >= $3
			  AND state IN ('proposed', 'sent', 'filled', 'unknown')`,
			req.WorkspaceID, intentID, since).Scan(&tradesToday); err != nil {
			return IntentResult{}, err
		}
	}
	decision := risk.Check(risk.State{
		Equity:        equity,
		MarginFree:    req.MarginFree,
		DayPnL:        dayPnL,
		OpenPositions: open,
		TradesToday:   tradesToday,
		ConsecLosses:  consecLosses,
		Now:           g.now().UTC(),
		Session:       session,
		Limits:        limits,
	}, risk.Order{RiskPct: req.RiskPct, EffectiveRiskPct: req.EffectiveRiskPct, RequiredMargin: req.RequiredMargin})
	if !decision.Allow {
		return reject(decision.Reason)
	}

	// Commit the intent row as sent BEFORE calling the external broker HTTP
	// bridge so a caller timeout/cancel or crash can never roll back the
	// idem_key and cause a duplicate order on retry.
	if _, err := tx.Exec(ctx, `UPDATE intents SET state = 'sent', reject_reason = '' WHERE id = $1`, intentID); err != nil {
		return IntentResult{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return IntentResult{}, err
	}

	brokerCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), brokerCallTimeout)
	defer cancel()
	fill, placeErr := g.broker.Place(brokerCtx, broker.Order{Symbol: req.Symbol, Side: req.Side, Volume: req.Volume, SL: req.SL, TP: req.TP})

	postCtx, postCancel := context.WithTimeout(context.WithoutCancel(ctx), postFillDBTimeout)
	defer postCancel()
	if placeErr != nil {
		if broker.IsRejection(placeErr) {
			reason := placeErr.Error()
			if _, uerr := g.pool.Exec(postCtx, `
				UPDATE intents SET state = 'rejected', reject_reason = $2 WHERE id = $1`,
				intentID, reason); uerr != nil {
				return IntentResult{}, uerr
			}
			return IntentResult{IntentID: intentID, State: "rejected", Reason: reason}, nil
		}
		if _, uerr := g.pool.Exec(postCtx, `
			UPDATE intents SET state = 'unknown', reject_reason = $2 WHERE id = $1`,
			intentID, placeErr.Error()); uerr != nil {
			return IntentResult{}, uerr
		}
		return IntentResult{IntentID: intentID, State: "unknown", Reason: placeErr.Error()}, nil
	}

	tx2, err := g.pool.Begin(postCtx)
	if err != nil {
		return IntentResult{}, err
	}
	defer func() { _ = tx2.Rollback(postCtx) }()

	var wsStatus string
	var pausedAt *time.Time
	var accountHalted, liveAllowed bool
	if err := tx2.QueryRow(postCtx, `
		SELECT w.status, w.paused_at, a.halted, gr.allow_live
		FROM workspaces w
		JOIN accounts a ON a.id = 1
		JOIN account_guardrails gr ON gr.account_id = 1
		WHERE w.id = $1
		FOR UPDATE OF w, a, gr`, req.WorkspaceID).Scan(
		&wsStatus, &pausedAt, &accountHalted, &liveAllowed); err != nil {
		if _, uerr := g.pool.Exec(postCtx, `
			UPDATE intents SET state = 'unknown', reject_reason = $2 WHERE id = $1`,
			intentID, "post-fill revalidation failed: "+err.Error()); uerr != nil {
			return IntentResult{}, errors.Join(err, uerr)
		}
		return IntentResult{}, fmt.Errorf("gateway: post-fill revalidation: %w", err)
	}
	guardReason := ""
	switch {
	case wsStatus != "live":
		guardReason = "workspace:no-longer-live after fill"
	case pausedAt != nil:
		guardReason = "workspace:paused after fill"
	case accountHalted:
		guardReason = "account:halted after fill"
	case !liveAllowed:
		guardReason = "live trading disabled after fill"
	}

	if _, err := tx2.Exec(postCtx, `
		INSERT INTO fills (intent_id, ticket, price, volume, commission, swap)
		VALUES ($1, $2, $3, $4, 0, 0)`, intentID, fill.Ticket, fill.Price, req.Volume); err != nil {
		return IntentResult{}, err
	}
	if _, err := tx2.Exec(postCtx, `
		INSERT INTO positions (workspace_id, ticket, symbol, side, volume, open_price, sl, initial_sl, tp, contract_size, tick_size, tick_value)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)`,
		req.WorkspaceID, fill.Ticket, req.Symbol, req.Side, req.Volume, fill.Price,
		req.SL, req.SL, req.TP, normalize(req.ContractSize), normalize(req.TickSize), normalize(req.TickValue)); err != nil {
		return IntentResult{}, err
	}
	if guardReason == "" {
		if _, err := tx2.Exec(postCtx, `UPDATE intents SET state = 'filled', reject_reason = '' WHERE id = $1`, intentID); err != nil {
			return IntentResult{}, err
		}
	} else {
		if _, err := tx2.Exec(postCtx, `
			UPDATE intents SET state = 'rejected', reject_reason = $2 WHERE id = $1`,
			intentID, guardReason); err != nil {
			return IntentResult{}, err
		}
	}
	if err := tx2.Commit(postCtx); err != nil {
		return IntentResult{}, err
	}

	if guardReason != "" {
		// The workspace/account changed between the pre-trade check and broker
		// fill. Fail closed: immediately flatten the untracked-risk position.
		closer, canClose := g.broker.(broker.Closer)
		var closePrice float64
		var closeErr error
		if !canClose {
			closeErr = errors.New("broker does not support emergency close")
		} else {
			closeCtx, closeCancel := context.WithTimeout(context.WithoutCancel(ctx), brokerCallTimeout)
			closePrice, closeErr = closer.Close(closeCtx, fill.Ticket)
			closeCancel()
		}
		if closeErr != nil {
			dbCtx, dbCancel := context.WithTimeout(context.WithoutCancel(ctx), postFillDBTimeout)
			defer dbCancel()
			finalReason := fmt.Sprintf("%s; emergency close failed: %v", guardReason, closeErr)
			if _, uerr := g.pool.Exec(dbCtx, `
				UPDATE intents SET state = 'filled', reject_reason = $2 WHERE id = $1`,
				intentID, finalReason); uerr != nil {
				return IntentResult{}, errors.Join(closeErr, uerr)
			}
			if herr := account.HaltNow(dbCtx, g.pool, finalReason, "post-fill-guard"); herr != nil {
				return IntentResult{}, errors.Join(closeErr, herr)
			}
			return IntentResult{IntentID: intentID, State: "filled", Reason: finalReason, Ticket: fill.Ticket, Price: fill.Price}, nil
		}
		var brokerProfit, commission, swap float64
		hasBrokerProfit := false
		if g.positionCosts != nil {
			ticketID, perr := strconv.ParseInt(fill.Ticket, 10, 64)
			if perr != nil {
				dbCtx, dbCancel := context.WithTimeout(context.WithoutCancel(ctx), postFillDBTimeout)
				defer dbCancel()
				finalReason := fmt.Sprintf("%s; emergency close at %.5f cost reconciliation pending: %v", guardReason, closePrice, perr)
				if _, uerr := g.pool.Exec(dbCtx, `
					UPDATE intents SET state = 'filled', reject_reason = $2 WHERE id = $1`,
					intentID, finalReason); uerr != nil {
					return IntentResult{}, uerr
				}
				return IntentResult{IntentID: intentID, State: "filled", Reason: finalReason, Ticket: fill.Ticket, Price: closePrice}, nil
			}
			costCtx, costCancel := context.WithTimeout(context.WithoutCancel(ctx), brokerCallTimeout)
			costs, cerr := g.positionCosts(costCtx, ticketID, 7)
			costCancel()
			if cerr != nil || !costs.HasExit {
				if cerr == nil {
					cerr = errors.New("closing deal not found")
				}
				dbCtx, dbCancel := context.WithTimeout(context.WithoutCancel(ctx), postFillDBTimeout)
				defer dbCancel()
				finalReason := fmt.Sprintf("%s; emergency close at %.5f cost reconciliation pending: %v", guardReason, closePrice, cerr)
				if _, uerr := g.pool.Exec(dbCtx, `
					UPDATE intents SET state = 'filled', reject_reason = $2 WHERE id = $1`,
					intentID, finalReason); uerr != nil {
					return IntentResult{}, uerr
				}
				return IntentResult{IntentID: intentID, State: "filled", Reason: finalReason, Ticket: fill.Ticket, Price: closePrice}, nil
			}
			brokerProfit, commission, swap = costs.Profit, costs.Commission, costs.Swap
			hasBrokerProfit = true
		}
		dbCtx, dbCancel := context.WithTimeout(context.WithoutCancel(ctx), postFillDBTimeout)
		_, cerr := g.RecordCloseWithCosts(dbCtx, fill.Ticket, closePrice, "post_fill_guard", brokerProfit, commission, swap, hasBrokerProfit)
		dbCancel()
		if cerr != nil {
			updateCtx, updateCancel := context.WithTimeout(context.WithoutCancel(ctx), postFillDBTimeout)
			defer updateCancel()
			finalReason := fmt.Sprintf("%s; emergency close at %.5f failed to reconcile: %v", guardReason, closePrice, cerr)
			if _, uerr := g.pool.Exec(updateCtx, `
				UPDATE intents SET state = 'filled', reject_reason = $2 WHERE id = $1`,
				intentID, finalReason); uerr != nil {
				return IntentResult{}, errors.Join(cerr, uerr)
			}
			return IntentResult{IntentID: intentID, State: "filled", Reason: finalReason, Ticket: fill.Ticket, Price: closePrice}, nil
		}
		return IntentResult{IntentID: intentID, State: "rejected", Reason: guardReason}, nil
	}

	nctx, ncancel := notifyCtx(postCtx)
	defer ncancel()
	_, _ = g.pool.Exec(nctx, `
		UPDATE copilot_signals
		SET status = 'acknowledged', decided_at = now()
		WHERE workspace_id = $1 AND side = $2 AND status = 'pending'
		  AND created_at >= now() - interval '5 minutes'`,
		req.WorkspaceID, req.Side)
	g.notifyIfFullMode(
		nctx, req.WorkspaceID, "trade_executed",
		fmt.Sprintf("[TRADE EXECUTED] %s %s %.4g lot @ %.5f | SL %.5f | TP %.5f | ticket %s",
			strings.ToUpper(req.Side), req.Symbol, req.Volume, fill.Price, req.SL, req.TP, fill.Ticket),
		map[string]any{
			"workspace_id": req.WorkspaceID, "symbol": req.Symbol, "side": req.Side,
			"volume": req.Volume, "price": fill.Price, "sl": req.SL, "tp": req.TP,
			"ticket": fill.Ticket,
		},
	)
	if g.onFill != nil {
		g.onFill(postCtx, FillEvent{
			IntentID:    intentID,
			Ticket:      fill.Ticket,
			IdemKey:     req.IdemKey,
			WorkspaceID: req.WorkspaceID,
			Instrument:  cfg.Instrument,
			Symbol:      req.Symbol,
			Side:        req.Side,
			EntryPrice:  fill.Price,
			SL:          req.SL,
			TP:          req.TP,
		})
	}
	return IntentResult{IntentID: intentID, State: "filled", Ticket: fill.Ticket, Price: fill.Price}, nil
}

// CloseResult is the recorded outcome of one exit.
type CloseResult struct {
	Ticket string  `json:"ticket"`
	PnL    float64 `json:"pnl"`
	R      float64 `json:"r_multiple"`
	Reason string  `json:"exit_reason"`
}

// RecordClose turns an open position into a closed trade. It is idempotent:
// a ticket that already has a trade row is not double counted.
func (g *Gateway) RecordClose(ctx context.Context, ticket string, closePrice float64, reason string) (CloseResult, error) {
	return g.RecordCloseWithCosts(ctx, ticket, closePrice, reason, 0, 0, 0, false)
}

// RecordCloseWithCosts closes an open position and persists actual broker
// commission, swap, and net PnL when supplied by a broker closing deal.
func (g *Gateway) RecordCloseWithCosts(
	ctx context.Context,
	ticket string,
	closePrice float64,
	reason string,
	brokerProfit, commission, swap float64,
	hasBrokerProfit bool,
) (CloseResult, error) {
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return CloseResult{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var id, workspaceID int64
	var symbol, side string
	var volume, openPrice, initialStop, tickSize, tickValue float64
	var openedAt time.Time
	err = tx.QueryRow(ctx, `
		SELECT id, workspace_id, symbol, side, volume, open_price, COALESCE(initial_sl, sl), tick_size, tick_value, opened_at
		FROM positions WHERE ticket = $1 FOR UPDATE`, ticket).
		Scan(&id, &workspaceID, &symbol, &side, &volume, &openPrice, &initialStop, &tickSize, &tickValue, &openedAt)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return CloseResult{}, ErrNotFound
		}
		return CloseResult{}, err
	}

	pnl, r := trade.ComputeNet(side, openPrice, closePrice, initialStop, volume, tickSize, tickValue, brokerProfit, commission, swap, hasBrokerProfit)
	tag, err := tx.Exec(ctx, `
		INSERT INTO trades (workspace_id, ticket, symbol, side, volume, open_price, close_price, pnl, r_multiple, exit_reason, commission, swap, opened_at)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
		ON CONFLICT (ticket) DO NOTHING`,
		workspaceID, ticket, symbol, side, volume, openPrice, closePrice, pnl, r, reason, commission, swap, openedAt)
	if err != nil {
		return CloseResult{}, err
	}
	if _, err := tx.Exec(ctx, `UPDATE fills SET commission = $1, swap = $2 WHERE ticket = $3`, commission, swap, ticket); err != nil {
		return CloseResult{}, err
	}
	if _, err := tx.Exec(ctx, `DELETE FROM positions WHERE id = $1`, id); err != nil {
		return CloseResult{}, err
	}
	closedNew := false
	if tag.RowsAffected() > 0 {
		closedNew = true
		if _, err := tx.Exec(ctx, `UPDATE accounts SET day_pnl = day_pnl + $1 WHERE id = 1`, pnl); err != nil {
			return CloseResult{}, err
		}
	}
	if err := tx.Commit(ctx); err != nil {
		return CloseResult{}, err
	}
	if closedNew {
		nctx, ncancel := notifyCtx(ctx)
		defer ncancel()
		g.notifyIfFullMode(
			nctx, workspaceID, "trade_closed",
			fmt.Sprintf("[TRADE CLOSED] %s %s %.4g lot %.5f -> %.5f | PnL %.2f | R %+.2f | %s | ticket %s",
				strings.ToUpper(side), symbol, volume, openPrice, closePrice, pnl, r, reason, ticket),
			map[string]any{
				"workspace_id": workspaceID, "symbol": symbol, "side": side,
				"volume": volume, "open_price": openPrice, "close_price": closePrice,
				"pnl": pnl, "r_multiple": r, "exit_reason": reason, "ticket": ticket,
			},
		)
	}
	return CloseResult{Ticket: ticket, PnL: pnl, R: r, Reason: reason}, nil
}

func normalize(v float64) float64 {
	if v <= 0 {
		return 1
	}
	return v
}

func (g *Gateway) State(ctx context.Context) (StateView, error) {
	var v StateView
	configuredTarget := GateTargetTrades
	if err := g.pool.QueryRow(ctx, `SELECT gate_target_trades FROM account_guardrails WHERE account_id = 1`).Scan(&configuredTarget); err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return v, err
	}
	if configuredTarget <= 0 {
		configuredTarget = GateTargetTrades
	}
	v.GateTarget = configuredTarget
	var id *int64
	var pausedAt *time.Time
	var pauseReason string
	err := g.pool.QueryRow(ctx, `SELECT id, paused_at, pause_reason FROM workspaces WHERE status = 'live'`).
		Scan(&id, &pausedAt, &pauseReason)
	if err == nil && id != nil {
		v.LiveWorkspaceID = *id
		v.Paused = pausedAt != nil
		v.PauseReason = pauseReason
		var rawParams []byte
		if err := g.pool.QueryRow(ctx, `
			SELECT params FROM workspace_configs WHERE workspace_id = $1`, *id).Scan(&rawParams); err != nil {
			return v, err
		}
		if len(rawParams) > 0 {
			var params map[string]any
			if err := json.Unmarshal(rawParams, &params); err != nil {
				return v, err
			}
			capPerDay, err := maxTradesPerDayFromParams(params)
			if err != nil {
				return v, err
			}
			v.GateTarget = gate.EffectiveTargetTrades(configuredTarget, capPerDay)
		}
	} else if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return v, err
	}
	if err := g.pool.QueryRow(ctx, `SELECT equity, day_pnl, halted FROM accounts WHERE id = 1`).Scan(&v.Equity, &v.DayPnL, &v.Halted); err != nil {
		return v, err
	}
	if err := g.pool.QueryRow(ctx, `SELECT allow_live FROM account_guardrails WHERE account_id = 1`).Scan(&v.AllowLive); err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return v, err
	}
	if err := g.pool.QueryRow(ctx, `
		SELECT EXISTS (SELECT 1 FROM bootstrap_markers WHERE name = 'default-paper-slots')`).Scan(&v.BootstrapReady); err != nil {
		return v, err
	}
	if v.LiveWorkspaceID != 0 {
		if err := g.pool.QueryRow(ctx, `
			SELECT count(*) FROM positions WHERE workspace_id = $1`, v.LiveWorkspaceID).Scan(&v.OpenPositions); err != nil {
			return v, err
		}
		if err := g.pool.QueryRow(ctx, `
			SELECT count(*) FROM intents WHERE workspace_id = $1 AND state = 'filled'`,
			v.LiveWorkspaceID).Scan(&v.Trades); err != nil {
			return v, err
		}
	}
	return v, nil
}

func (g *Gateway) Pnl(ctx context.Context) (PnlView, error) {
	var v PnlView
	err := g.pool.QueryRow(ctx, `
		SELECT count(*), COALESCE(sum(f.volume), 0), COALESCE(sum(f.commission), 0), COALESCE(sum(f.swap), 0)
		FROM fills f
		JOIN intents i ON i.id = f.intent_id
		JOIN workspaces w ON w.id = i.workspace_id
		WHERE w.status = 'live'`).Scan(&v.Trades, &v.Volume, &v.Commission, &v.Swap)
	return v, err
}

func (g *Gateway) loadContext(ctx context.Context, tx pgx.Tx, workspaceID, currentIntentID int64) (WorkspaceConfig, risk.Limits, float64, float64, int, int, bool, bool, error) {
	var cfg WorkspaceConfig
	var limits risk.Limits
	var equity, dayPnL float64
	var open, consecLosses int
	var halted, allowLive bool
	var dayStartAt *time.Time
	var paramsJSON []byte

	if err := tx.QueryRow(ctx, `
		SELECT instrument, broker_symbol, timeframe, session_start_utc, session_end_utc,
		       target_wr, target_rr, daily_dd_pct, strategy_family, params
		FROM workspace_configs WHERE workspace_id = $1`, workspaceID).Scan(
		&cfg.Instrument, &cfg.BrokerSymbol, &cfg.Timeframe, &cfg.SessionStartUTC,
		&cfg.SessionEndUTC, &cfg.TargetWR, &cfg.TargetRR, &cfg.DailyDDPct, &cfg.StrategyFamily, &paramsJSON,
	); err != nil {
		return cfg, limits, 0, 0, 0, 0, false, false, err
	}
	if len(paramsJSON) > 0 {
		cfg.Params = map[string]any{}
		if err := json.Unmarshal(paramsJSON, &cfg.Params); err != nil {
			return cfg, limits, 0, 0, 0, 0, false, false, err
		}
	}
	maxTradesPerDay, err := maxTradesPerDayFromParams(cfg.Params)
	if err != nil {
		return cfg, limits, 0, 0, 0, 0, false, false, err
	}
	limits.MaxTradesPerDay = maxTradesPerDay
	cfg.BrokerSymbol = g.resolveWorkspaceSymbol(ctx, tx, cfg.Instrument, cfg.BrokerSymbol)
	if err := tx.QueryRow(ctx, `
		SELECT max_risk_pct, daily_dd_pct, max_positions, max_consec_losses, allow_live, no_weekend_holding, no_overnight_holding FROM account_guardrails WHERE account_id = 1`).
		Scan(&limits.MaxRiskPct, &limits.DailyDDPct, &limits.MaxPositions, &limits.MaxConsecLosses, &allowLive, &limits.NoWeekendHolding, &limits.NoOvernightHolding); err != nil {
		return cfg, limits, 0, 0, 0, 0, false, false, err
	}
	limits.DailyDDPct = effectiveDailyDD(limits.DailyDDPct, cfg.DailyDDPct)
	if err := tx.QueryRow(ctx, `SELECT equity, day_pnl, day_start_at, halted FROM accounts WHERE id = 1`).
		Scan(&equity, &dayPnL, &dayStartAt, &halted); err != nil {
		return cfg, limits, 0, 0, 0, 0, false, false, err
	}
	// Count open positions account-wide so account_guardrails.max_positions is
	// never bypassed across workspace transitions. Pending/unknown intents also
	// hold a slot fail-closed until reconciled.
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&open); err != nil {
		return cfg, limits, 0, 0, 0, 0, false, false, err
	}
	var pending int
	if err := tx.QueryRow(ctx, `
		SELECT count(*) FROM intents
		WHERE workspace_id = $1 AND id <> $2 AND state IN ('proposed', 'sent', 'unknown')`,
		workspaceID, currentIntentID).Scan(&pending); err != nil {
		return cfg, limits, 0, 0, 0, 0, false, false, err
	}
	open += pending
	if limits.MaxConsecLosses > 0 {
		since := account.TradingDayStart(cfg.SessionStartUTC, g.now())
		if dayStartAt != nil && dayStartAt.UTC().After(since) {
			since = dayStartAt.UTC()
		}
		rows, err := tx.Query(ctx, `
			SELECT pnl FROM trades
			WHERE workspace_id = $1 AND closed_at >= $2
			ORDER BY closed_at DESC, id DESC LIMIT $3`, workspaceID, since, limits.MaxConsecLosses)
		if err != nil {
			return cfg, limits, 0, 0, 0, 0, false, false, err
		}
		for rows.Next() {
			var pnl float64
			if err := rows.Scan(&pnl); err != nil {
				rows.Close()
				return cfg, limits, 0, 0, 0, 0, false, false, err
			}
			if pnl < 0 {
				consecLosses++
			} else {
				break
			}
		}
		if err := rows.Err(); err != nil {
			rows.Close()
			return cfg, limits, 0, 0, 0, 0, false, false, err
		}
		rows.Close()
	}
	return cfg, limits, equity, dayPnL, open, consecLosses, halted, allowLive, nil
}

// effectiveDailyDD returns the tighter of the account ceiling and the
// workspace limit. A zero workspace value means "inherit the ceiling".
func effectiveDailyDD(accountCeiling, workspaceDD float64) float64 {
	if workspaceDD > 0 && (accountCeiling <= 0 || workspaceDD < accountCeiling) {
		return workspaceDD
	}
	return accountCeiling
}

func buildSession(cfg WorkspaceConfig, now time.Time) (risk.Session, error) {
	startOff, err := parseClock(cfg.SessionStartUTC)
	if err != nil {
		return risk.Session{}, err
	}
	endOff, err := parseClock(cfg.SessionEndUTC)
	if err != nil {
		return risk.Session{}, err
	}
	u := now.UTC()
	midnight := time.Date(u.Year(), u.Month(), u.Day(), 0, 0, 0, 0, time.UTC)
	start := midnight.Add(startOff)
	end := midnight.Add(endOff)
	if startOff == endOff {
		// 24/7 continuous window (e.g. 00:00-00:00 for BTCUSD).
		return risk.Session{Start: midnight, End: midnight.Add(24 * time.Hour)}, nil
	}
	if endOff > startOff {
		return risk.Session{Start: start, End: end}, nil
	}
	// Cross-midnight window (e.g. 22:00-02:00): if now is before today's end,
	// we are still inside the session that opened yesterday.
	if u.Before(end) {
		return risk.Session{Start: start.Add(-24 * time.Hour), End: end}, nil
	}
	return risk.Session{Start: start, End: end.Add(24 * time.Hour)}, nil
}

func parseClock(v string) (time.Duration, error) {
	parts := strings.Split(v, ":")
	if len(parts) != 2 {
		return 0, fmt.Errorf("gateway: clock %q must be HH:MM", v)
	}
	h, err := strconv.Atoi(parts[0])
	if err != nil || h < 0 || h > 23 {
		return 0, fmt.Errorf("gateway: hour in %q is invalid", v)
	}
	m, err := strconv.Atoi(parts[1])
	if err != nil || m < 0 || m > 59 {
		return 0, fmt.Errorf("gateway: minute in %q is invalid", v)
	}
	return time.Duration(h)*time.Hour + time.Duration(m)*time.Minute, nil
}

func samePayload(a, b []byte) bool {
	var x, y any
	if json.Unmarshal(a, &x) != nil || json.Unmarshal(b, &y) != nil {
		return false
	}
	return fmt.Sprint(x) == fmt.Sprint(y)
}

func isUniqueViolation(err error) bool {
	var pgErr *pgconn.PgError
	return errors.As(err, &pgErr) && pgErr.Code == "23505"
}
