package gateway

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5"
)

const ReplayWindowDuration = 180 * 24 * time.Hour

var (
	ErrReplayBusy          = errors.New("gateway: a replay test is already running for this symbol/timeframe")
	ErrReplayCursorMissing = errors.New("gateway: replay cursor missing; run replay backfill first")
)

// ReplayProfile is the immutable account-profile snapshot captured when a
// replay test or paper track starts. Guardrails and gate thresholds both come
// from it.
type ReplayProfile struct {
	Profile            string  `json:"profile"`
	MaxRiskPct         float64 `json:"max_risk_pct"`
	DailyDDPct         float64 `json:"daily_dd_pct"`
	WeeklyDDPct        float64 `json:"weekly_dd_pct"`
	KillDDPct          float64 `json:"kill_dd_pct"`
	MaxPositions       int     `json:"max_positions"`
	MaxConsecLosses    int     `json:"max_consec_losses"`
	DDMode             string  `json:"dd_mode"`
	ProfitTargetPct    float64 `json:"profit_target_pct"`
	NoWeekendHolding   bool    `json:"no_weekend_holding"`
	NoOvernightHolding bool    `json:"no_overnight_holding"`
	GateTargetTrades   int     `json:"gate_target_trades"`
	GateMinExpectancyR float64 `json:"gate_min_expectancy_r"`
	GateMinPF          float64 `json:"gate_min_profit_factor"`
	GateMaxDDR         float64 `json:"gate_max_drawdown_r"`
	GateMinLast50R     float64 `json:"gate_min_last50_r"`
}

func ProfileHash(p ReplayProfile) string { return profileFingerprint(p) }

func LoadReplayProfileTx(ctx context.Context, tx pgx.Tx) (ReplayProfile, error) {
	p, _, _, err := loadReplayProfileTx(ctx, tx)
	return p, err
}

func profileFingerprint(p ReplayProfile) string {
	p.Profile = ""
	raw, _ := json.Marshal(p)
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

func loadReplayProfileTx(ctx context.Context, tx pgx.Tx) (ReplayProfile, []byte, string, error) {
	var p ReplayProfile
	err := tx.QueryRow(ctx, `
		SELECT profile, max_risk_pct, daily_dd_pct, weekly_dd_pct, kill_dd_pct,
		       max_positions, max_consec_losses, dd_mode, profit_target_pct,
		       no_weekend_holding, no_overnight_holding,
		       gate_target_trades, gate_min_expectancy_r, gate_min_profit_factor,
		       gate_max_drawdown_r, gate_min_last50_r
		FROM account_guardrails WHERE account_id = 1`).Scan(
		&p.Profile, &p.MaxRiskPct, &p.DailyDDPct, &p.WeeklyDDPct, &p.KillDDPct,
		&p.MaxPositions, &p.MaxConsecLosses, &p.DDMode, &p.ProfitTargetPct,
		&p.NoWeekendHolding, &p.NoOvernightHolding,
		&p.GateTargetTrades, &p.GateMinExpectancyR, &p.GateMinPF,
		&p.GateMaxDDR, &p.GateMinLast50R,
	)
	if err != nil {
		return ReplayProfile{}, nil, "", fmt.Errorf("gateway: load account profile: %w", err)
	}
	raw, err := json.Marshal(p)
	if err != nil {
		return ReplayProfile{}, nil, "", err
	}
	return p, raw, profileFingerprint(p), nil
}

func prepareReplayTestTx(
	ctx context.Context, tx pgx.Tx, workspaceID int64,
	symbol, timeframe string, now time.Time,
) (int64, error) {
	var cursor time.Time
	var active *int64
	err := tx.QueryRow(ctx, `
		SELECT replay_cursor_ts, active_replay_test_id
		FROM replay_cursors
		WHERE symbol = $1 AND timeframe = $2
		FOR UPDATE`, symbol, timeframe).Scan(&cursor, &active)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return 0, fmt.Errorf("%w for %s/%s", ErrReplayCursorMissing, symbol, timeframe)
		}
		return 0, err
	}
	if active != nil {
		return 0, ErrReplayBusy
	}
	_, snapshot, hash, err := loadReplayProfileTx(ctx, tx)
	if err != nil {
		return 0, err
	}
	var testID int64
	err = tx.QueryRow(ctx, `
		INSERT INTO replay_tests
			(workspace_id, created_at, start_bar_ts, window_end_ts, profile_snapshot, profile_hash)
		VALUES ($1, $2, $3, $4, $5, $6)
		RETURNING id`,
		workspaceID, now, cursor, cursor.Add(ReplayWindowDuration), snapshot, hash).Scan(&testID)
	if err != nil {
		return 0, err
	}
	if _, err := tx.Exec(ctx, `
		UPDATE replay_cursors
		SET active_replay_test_id = $3, updated_at = $4
		WHERE symbol = $1 AND timeframe = $2`,
		symbol, timeframe, testID, now); err != nil {
		return 0, err
	}
	return testID, nil
}

// startPaperTrackTx creates/resets the workspace's continuous realtime paper
// track. It never gates promotion; it is the parallel live-data shadow.
func startPaperTrackTx(
	ctx context.Context, tx pgx.Tx, workspaceID int64,
	symbol, timeframe string, now time.Time,
) error {
	var realtimeCursor time.Time
	err := tx.QueryRow(ctx, `
		SELECT realtime_cursor_ts FROM replay_cursors
		WHERE symbol = $1 AND timeframe = $2 FOR UPDATE`, symbol, timeframe).Scan(&realtimeCursor)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return fmt.Errorf("%w for %s/%s", ErrReplayCursorMissing, symbol, timeframe)
		}
		return err
	}
	start := now
	if realtimeCursor.After(start) {
		start = realtimeCursor
	}
	var equity float64 = 10000
	if err := tx.QueryRow(ctx, `SELECT COALESCE(MIN(equity), 10000) FROM accounts WHERE id = 1`).Scan(&equity); err != nil {
		if !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
	}
	if equity <= 0 {
		equity = 10000
	}
	_, snapshot, _, err := loadReplayProfileTx(ctx, tx)
	if err != nil {
		return err
	}
	if _, err := tx.Exec(ctx, `
		UPDATE paper_tracks
		SET status = 'cancelled', finished_at = $2, updated_at = $2
		WHERE workspace_id = $1 AND status = 'running'`, workspaceID, now); err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `
		INSERT INTO paper_tracks
			(workspace_id, start_bar_ts, initial_equity, equity, profile_snapshot, status)
		VALUES ($1, $2, $3, $3, $4, 'running')`,
		workspaceID, start, equity, snapshot)
	return err
}

// RequeueDraftReplayTestsTx cancels running/passed replay tests and queues
// fresh ones with the updated profile snapshot.
func RequeueDraftReplayTestsTx(ctx context.Context, tx pgx.Tx, now time.Time) error {
	rows, err := tx.Query(ctx, `
		SELECT w.id, c.broker_symbol, c.timeframe
		FROM workspaces w
		JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE w.status IN ('draft', 'paper')
		ORDER BY w.id ASC`)
	if err != nil {
		return err
	}
	type draft struct {
		id         int64
		symbol, tf string
	}
	var drafts []draft
	for rows.Next() {
		var d draft
		if err := rows.Scan(&d.id, &d.symbol, &d.tf); err != nil {
			rows.Close()
			return err
		}
		drafts = append(drafts, d)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return err
	}
	rows.Close()
	for _, d := range drafts {
		if _, err := tx.Exec(ctx, `
			UPDATE replay_cursors
			SET active_replay_test_id = NULL, updated_at = $3
			WHERE symbol = $1 AND timeframe = $2
			  AND active_replay_test_id IN (
				SELECT id FROM replay_tests WHERE workspace_id = $4 AND status = 'running'
			  )`, d.symbol, d.tf, now, d.id); err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, `
			UPDATE replay_tests
			SET status = 'cancelled', finished_at = $2, error = 'account profile changed'
			WHERE workspace_id = $1 AND status IN ('running', 'passed')`, d.id, now); err != nil {
			return err
		}
	}
	for _, d := range drafts {
		if _, err := prepareReplayTestTx(ctx, tx, d.id, d.symbol, d.tf, now); err != nil {
			return err
		}
	}
	return nil
}

func stopWorkspacePaperTrackTx(ctx context.Context, tx pgx.Tx, workspaceID int64, status string, now time.Time) error {
	_, err := tx.Exec(ctx, `
		UPDATE paper_tracks
		SET status = $2, finished_at = $3, updated_at = $3
		WHERE workspace_id = $1 AND status = 'running'`, workspaceID, status, now)
	return err
}
