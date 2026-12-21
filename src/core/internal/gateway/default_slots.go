package gateway

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"

	"github.com/jackc/pgx/v5"
)

// ErrDefaultSlotsPending means broker history/canonical symbols are not ready
// yet; the lifecycle retries without marking bootstrap complete.
var ErrDefaultSlotsPending = errors.New("gateway: default paper slots pending canonical history")

type defaultPaperSlotSeed struct {
	Instrument     string
	StrategyFamily string
	Params         map[string]any
}

var defaultPaperSlotSeeds = []defaultPaperSlotSeed{
	{
		Instrument:     "BTCUSD",
		StrategyFamily: "donchian-breakout",
		Params:         map[string]any{},
	},
	{
		Instrument:     "USTEC",
		StrategyFamily: "htf-trend-pullback",
		Params:         map[string]any{},
	},
	{
		Instrument:     "XAUUSD",
		StrategyFamily: "dv-zscore-regime",
		Params:         map[string]any{},
	},
}

func defaultPaperSlotsEnabled() bool {
	raw := strings.ToLower(strings.TrimSpace(os.Getenv("DEFAULT_PAPER_SLOTS")))
	switch raw {
	case "0", "false", "no", "off":
		return false
	default:
		return true
	}
}

func buildDefaultPaperSlotConfigs(brokerSymbols map[string]string, dailyDD float64) ([]WorkspaceConfig, error) {
	if dailyDD <= 0 {
		dailyDD = 3
	}
	configs := make([]WorkspaceConfig, 0, len(defaultPaperSlotSeeds))
	for _, seed := range defaultPaperSlotSeeds {
		brokerSymbol := strings.TrimSpace(brokerSymbols[seed.Instrument])
		if brokerSymbol == "" {
			return nil, fmt.Errorf("%w: canonical symbol %s is unresolved", ErrDefaultSlotsPending, seed.Instrument)
		}
		cfg := WorkspaceConfig{
			Instrument:      seed.Instrument,
			BrokerSymbol:    brokerSymbol,
			Timeframe:       "M15",
			SessionStartUTC: "00:00",
			SessionEndUTC:   "23:59",
			TargetWR:        55,
			TargetRR:        2,
			DailyDDPct:      dailyDD,
			StrategyFamily:  seed.StrategyFamily,
			Params:          seed.Params,
		}
		if err := cfg.Validate(); err != nil {
			return nil, fmt.Errorf("gateway: invalid default slot %s: %w", seed.Instrument, err)
		}
		configs = append(configs, cfg)
	}
	return configs, nil
}

// EnsureDefaultPaperSlots creates the three default canonical paper slots once
// on a fresh database. Existing installations with any workspace are left
// untouched. The marker prevents re-seeding after an operator deletes slots.
func (g *Gateway) EnsureDefaultPaperSlots(ctx context.Context) (int, error) {
	if !defaultPaperSlotsEnabled() {
		_, err := g.pool.Exec(ctx, `
			INSERT INTO bootstrap_markers (name) VALUES ('default-paper-slots')
			ON CONFLICT (name) DO NOTHING`)
		return 0, err
	}
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	if _, err := tx.Exec(ctx, `SELECT pg_advisory_xact_lock(74839201)`); err != nil {
		return 0, err
	}
	var done bool
	if err := tx.QueryRow(ctx, `
		SELECT EXISTS (SELECT 1 FROM bootstrap_markers WHERE name = 'default-paper-slots')`).Scan(&done); err != nil {
		return 0, err
	}
	if done {
		return 0, tx.Commit(ctx)
	}
	var existing int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM workspaces`).Scan(&existing); err != nil {
		return 0, err
	}
	if existing > 0 {
		if _, err := tx.Exec(ctx, `
			INSERT INTO bootstrap_markers (name) VALUES ('default-paper-slots')
			ON CONFLICT (name) DO NOTHING`); err != nil {
			return 0, err
		}
		return 0, tx.Commit(ctx)
	}

	var dailyDD float64
	err = tx.QueryRow(ctx, `SELECT daily_dd_pct FROM account_guardrails WHERE account_id = 1`).Scan(&dailyDD)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return 0, err
	}
	instruments := make([]string, 0, len(defaultPaperSlotSeeds))
	for _, seed := range defaultPaperSlotSeeds {
		instruments = append(instruments, seed.Instrument)
	}
	rows, err := tx.Query(ctx, `
		SELECT canonical, COALESCE(broker_symbol, '')
		FROM canonical_symbols
		WHERE canonical = ANY($1)`, instruments)
	if err != nil {
		return 0, err
	}
	brokerSymbols := make(map[string]string, len(instruments))
	for rows.Next() {
		var instrument, symbol string
		if err := rows.Scan(&instrument, &symbol); err != nil {
			rows.Close()
			return 0, err
		}
		brokerSymbols[instrument] = symbol
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return 0, err
	}
	rows.Close()

	configs, err := buildDefaultPaperSlotConfigs(brokerSymbols, dailyDD)
	if err != nil {
		return 0, err
	}
	now := g.now().UTC()
	for _, cfg := range configs {
		paramsJSON, err := json.Marshal(cfg.Params)
		if err != nil {
			return 0, err
		}
		hash, err := cfg.Hash()
		if err != nil {
			return 0, err
		}
		var id int64
		err = tx.QueryRow(ctx, `
			INSERT INTO workspaces
				(name, status, config_hash, created_by, instrument, auto_generated)
			VALUES ($1, 'paper', $2, 'core-bootstrap', $3, true)
			RETURNING id`,
			"default-"+cfg.Instrument, hash, cfg.Instrument).Scan(&id)
		if err != nil {
			if isUniqueViolation(err) {
				return 0, ErrDuplicateConfig
			}
			return 0, err
		}
		if _, err := tx.Exec(ctx, `
			INSERT INTO workspace_configs
				(workspace_id, instrument, broker_symbol, timeframe, session_start_utc,
				 session_end_utc, target_wr, target_rr, daily_dd_pct, strategy_family, params)
			VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)`,
			id, cfg.Instrument, cfg.BrokerSymbol, cfg.Timeframe, cfg.SessionStartUTC,
			cfg.SessionEndUTC, cfg.TargetWR, cfg.TargetRR, cfg.DailyDDPct,
			cfg.StrategyFamily, paramsJSON); err != nil {
			return 0, err
		}
		if err := startPaperTrackTx(ctx, tx, id, cfg.BrokerSymbol, cfg.Timeframe, now); err != nil {
			if errors.Is(err, ErrReplayCursorMissing) {
				return 0, fmt.Errorf("%w: %v", ErrDefaultSlotsPending, err)
			}
			return 0, err
		}
	}
	if _, err := tx.Exec(ctx, `
		INSERT INTO bootstrap_markers (name) VALUES ('default-paper-slots')
		ON CONFLICT (name) DO NOTHING`); err != nil {
		return 0, err
	}
	if err := tx.Commit(ctx); err != nil {
		return 0, err
	}
	return len(configs), nil
}
