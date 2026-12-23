package gateway

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/jackc/pgx/v5"
)

// UpdateTradeWindow edits only the UTC trading session window in place.
// Drafts restart their shadow forward test because the configuration changed;
// a live workspace applies the new window to subsequent order intents.
func (g *Gateway) UpdateTradeWindow(ctx context.Context, id int64, start, end string) (WorkspaceConfig, error) {
	start = strings.TrimSpace(start)
	end = strings.TrimSpace(end)
	if start == "" || end == "" {
		return WorkspaceConfig{}, fmt.Errorf("%w: session_start_utc and session_end_utc are required", ErrInvalidRequest)
	}
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return WorkspaceConfig{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var status string
	if err := tx.QueryRow(ctx, `SELECT status FROM workspaces WHERE id = $1 FOR UPDATE`, id).Scan(&status); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return WorkspaceConfig{}, ErrNotFound
		}
		return WorkspaceConfig{}, err
	}
	if status == "archived" {
		return WorkspaceConfig{}, ErrWorkspaceStatus
	}

	var cfg WorkspaceConfig
	var paramsJSON []byte
	if err := tx.QueryRow(ctx, `
		SELECT instrument, broker_symbol, timeframe, session_start_utc, session_end_utc,
		       target_wr, target_rr, daily_dd_pct, strategy_family, params
		FROM workspace_configs WHERE workspace_id = $1 FOR UPDATE`, id).
		Scan(&cfg.Instrument, &cfg.BrokerSymbol, &cfg.Timeframe,
			&cfg.SessionStartUTC, &cfg.SessionEndUTC,
			&cfg.TargetWR, &cfg.TargetRR, &cfg.DailyDDPct,
			&cfg.StrategyFamily, &paramsJSON); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return WorkspaceConfig{}, ErrNotFound
		}
		return WorkspaceConfig{}, err
	}
	if len(paramsJSON) > 0 {
		cfg.Params = map[string]any{}
		if err := json.Unmarshal(paramsJSON, &cfg.Params); err != nil {
			return WorkspaceConfig{}, err
		}
	}
	oldStart, oldEnd := cfg.SessionStartUTC, cfg.SessionEndUTC
	cfg.SessionStartUTC = start
	cfg.SessionEndUTC = end
	effectiveSymbol := g.resolveWorkspaceSymbol(ctx, tx, cfg.Instrument, cfg.BrokerSymbol)
	if err := cfg.Validate(); err != nil {
		return WorkspaceConfig{}, fmt.Errorf("%w: %v", ErrInvalidConfig, err)
	}
	if start == oldStart && end == oldEnd {
		return cfg, tx.Commit(ctx)
	}
	hash, err := cfg.Hash()
	if err != nil {
		return WorkspaceConfig{}, err
	}
	if _, err := tx.Exec(ctx, `UPDATE workspaces SET config_hash = $2 WHERE id = $1`, id, hash); err != nil {
		if isUniqueViolation(err) {
			return WorkspaceConfig{}, ErrDuplicateConfig
		}
		return WorkspaceConfig{}, err
	}
	if _, err := tx.Exec(ctx, `
		UPDATE workspace_configs
		SET session_start_utc = $2, session_end_utc = $3
		WHERE workspace_id = $1`, id, start, end); err != nil {
		return WorkspaceConfig{}, err
	}
	if status == "draft" || status == "paper" {
		now := g.now().UTC()
		if _, err := tx.Exec(ctx, `
			UPDATE replay_cursors rc
			SET replay_cursor_ts = GREATEST(rc.replay_cursor_ts, COALESCE(rt.last_bar_ts, rc.replay_cursor_ts)),
			    active_replay_test_id = NULL, updated_at = $3
			FROM replay_tests rt
			WHERE rc.symbol = $1 AND rc.timeframe = $2
			  AND rt.workspace_id = $4 AND rt.status = 'running'
			  AND rc.active_replay_test_id = rt.id`, effectiveSymbol, cfg.Timeframe, now, id); err != nil {
			return WorkspaceConfig{}, err
		}
		if _, err := tx.Exec(ctx, `
			UPDATE replay_tests
			SET status = 'cancelled', finished_at = $2, error = 'trade window updated'
			WHERE workspace_id = $1 AND status IN ('running', 'passed')`, id, now); err != nil {
			return WorkspaceConfig{}, err
		}
		if _, err := prepareReplayTestTx(ctx, tx, id, effectiveSymbol, cfg.Timeframe, now); err != nil {
			return WorkspaceConfig{}, err
		}
		if status == "paper" {
			if err := startPaperTrackTx(ctx, tx, id, effectiveSymbol, cfg.Timeframe, now); err != nil {
				return WorkspaceConfig{}, err
			}
		}
	}
	if err := tx.Commit(ctx); err != nil {
		return WorkspaceConfig{}, err
	}
	return cfg, nil
}
