package gateway

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"time"

	"github.com/jackc/pgx/v5"

	"hermes-quant/core/internal/canonical"
	"hermes-quant/core/internal/gate"
)

const ReplayWindowDuration = 180 * 24 * time.Hour

type gateQuerier interface {
	Query(context.Context, string, ...any) (pgx.Rows, error)
	QueryRow(context.Context, string, ...any) pgx.Row
}

type WorkspaceGateResult struct {
	Verdict gate.Verdict   `json:"verdict"`
	Sources map[string]int `json:"sources"`
}

func EvaluateWorkspaceGateTx(ctx context.Context, tx pgx.Tx, workspaceID int64) (WorkspaceGateResult, error) {
	return evaluateWorkspaceGate(ctx, tx, workspaceID)
}

func (g *Gateway) EvaluateWorkspaceGate(ctx context.Context, workspaceID int64) (WorkspaceGateResult, error) {
	return evaluateWorkspaceGate(ctx, g.pool, workspaceID)
}

func workspaceMaxTradesPerDayTx(ctx context.Context, q gateQuerier, workspaceID int64) (int, error) {
	var raw []byte
	if err := q.QueryRow(ctx, `
		SELECT params FROM workspace_configs WHERE workspace_id = $1`, workspaceID).Scan(&raw); err != nil {
		return 0, err
	}
	if len(raw) == 0 {
		return 0, nil
	}
	var params map[string]any
	if err := json.Unmarshal(raw, &params); err != nil {
		return 0, err
	}
	return maxTradesPerDayFromParams(params)
}

func evaluateWorkspaceGate(ctx context.Context, q gateQuerier, workspaceID int64) (WorkspaceGateResult, error) {
	th := gate.DefaultThresholds()
	if err := q.QueryRow(ctx, `
		SELECT gate_target_trades, gate_min_expectancy_r, gate_min_profit_factor,
		       gate_max_drawdown_r, gate_min_last50_r
		FROM account_guardrails WHERE account_id = 1`).Scan(
		&th.TargetTrades, &th.MinExpectancy, &th.MinProfitFactor,
		&th.MaxDrawdownR, &th.MinLast50); err != nil {
		return WorkspaceGateResult{}, err
	}
	var sessionStart string
	if err := q.QueryRow(ctx, `
		SELECT session_start_utc FROM workspace_configs WHERE workspace_id = $1`, workspaceID).Scan(&sessionStart); err != nil {
		return WorkspaceGateResult{}, err
	}
	capPerDay, err := workspaceMaxTradesPerDayTx(ctx, q, workspaceID)
	if err != nil {
		return WorkspaceGateResult{}, err
	}
	th.TargetTrades = gate.EffectiveTargetTrades(th.TargetTrades, capPerDay)
	rows, err := q.Query(ctx, `
		SELECT r_multiple, source, ts FROM (
			SELECT rt.r_multiple::double precision AS r_multiple,
			       'historical_paper'::text AS source,
			       rt.closed_at AS ts, rt.id AS tie
			FROM replay_trades rt
			JOIN replay_tests rtest ON rtest.id = rt.replay_test_id
			WHERE rtest.workspace_id = $1 AND rtest.status <> 'cancelled'
			UNION ALL
			SELECT pt.r_multiple::double precision,
			       'paper'::text,
			       pt.closed_at, pt.id
			FROM paper_trades pt
			JOIN paper_tracks track ON track.id = pt.track_id
			JOIN workspaces w ON w.id = track.workspace_id
			WHERE track.workspace_id = $1 AND track.status = 'running'
			  AND (w.status <> 'live' OR w.live_activated_at IS NULL
			       OR pt.opened_at < w.live_activated_at)
			UNION ALL
			SELECT t.r_multiple::double precision,
			       'live'::text,
			       t.closed_at, t.id
			FROM trades t
			WHERE t.workspace_id = $1
		) recent
		ORDER BY ts DESC, tie DESC
		LIMIT 5000`, workspaceID)
	if err != nil {
		return WorkspaceGateResult{}, err
	}
	defer rows.Close()
	samples := make([]gate.Sample, 0, 256)
	sources := map[string]int{"historical_paper": 0, "paper": 0, "live": 0}
	for rows.Next() {
		var rMultiple float64
		var source string
		var ts time.Time
		if err := rows.Scan(&rMultiple, &source, &ts); err != nil {
			return WorkspaceGateResult{}, err
		}
		samples = append(samples, gate.Sample{R: rMultiple, ClosedAt: ts.UTC().Unix()})
		if _, ok := sources[source]; ok {
			sources[source]++
		}
	}
	if err := rows.Err(); err != nil {
		return WorkspaceGateResult{}, err
	}
	for i, j := 0, len(samples)-1; i < j; i, j = i+1, j-1 {
		samples[i], samples[j] = samples[j], samples[i]
	}
	return WorkspaceGateResult{
		Verdict: gate.EvaluateSamplesWithThresholds(samples, th, sessionStart),
		Sources: sources,
	}, nil
}

var (
	ErrReplayBusy            = errors.New("gateway: a replay test is already running for this symbol/timeframe")
	ErrReplayCursorMissing   = errors.New("gateway: replay cursor missing; run replay backfill first")
	ErrReplayRunwayExhausted = errors.New("gateway: replay cursor has insufficient historical runway before now")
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

func insertReplayTestTx(
	ctx context.Context, tx pgx.Tx, workspaceID int64,
	start, end, now time.Time,
) (int64, error) {
	p, snapshot, hash, err := loadReplayProfileTx(ctx, tx)
	if err != nil {
		return 0, err
	}
	capPerDay, err := workspaceMaxTradesPerDayTx(ctx, tx, workspaceID)
	if err != nil {
		return 0, err
	}
	if capPerDay > 0 {
		p.GateTargetTrades = gate.EffectiveTargetTrades(p.GateTargetTrades, capPerDay)
		snapshot, err = json.Marshal(p)
		if err != nil {
			return 0, err
		}
		hash = profileFingerprint(p)
	}
	var testID int64
	if err := tx.QueryRow(ctx, `
		INSERT INTO replay_tests
			(workspace_id, created_at, start_bar_ts, window_end_ts, profile_snapshot, profile_hash)
		VALUES ($1, $2, $3, $4, $5, $6)
		RETURNING id`,
		workspaceID, now, start, end, snapshot, hash).Scan(&testID); err != nil {
		return 0, err
	}
	return testID, nil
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
	if cursor.Add(ReplayWindowDuration).After(now.Add(5 * time.Minute)) {
		return 0, fmt.Errorf("%w for %s/%s (cursor=%s)", ErrReplayRunwayExhausted, symbol, timeframe, cursor.UTC().Format(time.RFC3339))
	}
	testID, err := insertReplayTestTx(ctx, tx, workspaceID, cursor, cursor.Add(ReplayWindowDuration), now)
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

func requeueReplayTestWindowTx(
	ctx context.Context, tx pgx.Tx, workspaceID int64,
	symbol, timeframe string, start, end, now time.Time,
) error {
	var active *int64
	err := tx.QueryRow(ctx, `
		SELECT active_replay_test_id
		FROM replay_cursors
		WHERE symbol = $1 AND timeframe = $2
		FOR UPDATE`, symbol, timeframe).Scan(&active)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return fmt.Errorf("%w for %s/%s", ErrReplayCursorMissing, symbol, timeframe)
		}
		return err
	}
	if active != nil {
		return ErrReplayBusy
	}
	testID, err := insertReplayTestTx(ctx, tx, workspaceID, start, end, now)
	if err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `
		UPDATE replay_cursors
		SET active_replay_test_id = $3, updated_at = $4
		WHERE symbol = $1 AND timeframe = $2`,
		symbol, timeframe, testID, now)
	return err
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
	return requeueDraftReplayTestsTx(ctx, tx, now, func(ctx context.Context, q canonical.Querier, instrument, stored string) string {
		return canonical.WorkspaceBrokerSymbol(ctx, q, instrument, stored)
	})
}

func (g *Gateway) RequeueDraftReplayTestsTx(ctx context.Context, tx pgx.Tx, now time.Time) error {
	return requeueDraftReplayTestsTx(ctx, tx, now, g.resolveWorkspaceSymbol)
}

func requeueDraftReplayTestsTx(
	ctx context.Context, tx pgx.Tx, now time.Time,
	resolve func(context.Context, canonical.Querier, string, string) string,
) error {
	rows, err := tx.Query(ctx, `
		SELECT w.id, c.instrument, c.broker_symbol, c.timeframe
		FROM workspaces w
		JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE w.status IN ('draft', 'paper')
		ORDER BY w.id ASC`)
	if err != nil {
		return err
	}
	type draft struct {
		id                 int64
		instrument, symbol string
		tf                 string
	}
	var drafts []draft
	for rows.Next() {
		var d draft
		if err := rows.Scan(&d.id, &d.instrument, &d.symbol, &d.tf); err != nil {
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
	for i := range drafts {
		drafts[i].symbol = resolve(ctx, tx, drafts[i].instrument, drafts[i].symbol)
	}
	for _, d := range drafts {
		if _, err := tx.Exec(ctx, `
			UPDATE replay_cursors rc
			SET replay_cursor_ts = GREATEST(rc.replay_cursor_ts, COALESCE(rt.last_bar_ts, rc.replay_cursor_ts)),
			    active_replay_test_id = NULL, updated_at = $3
			FROM replay_tests rt
			WHERE rc.symbol = $1 AND rc.timeframe = $2
			  AND rt.workspace_id = $4 AND rt.status = 'running'
			  AND rc.active_replay_test_id = rt.id`, d.symbol, d.tf, now, d.id); err != nil {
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
		var start, end time.Time
		err := tx.QueryRow(ctx, `
			SELECT start_bar_ts, window_end_ts
			FROM replay_tests
			WHERE workspace_id = $1 AND window_end_ts <= $2
			ORDER BY created_at DESC, id DESC
			LIMIT 1`, d.id, now).Scan(&start, &end)
		if err == nil {
			if err := requeueReplayTestWindowTx(ctx, tx, d.id, d.symbol, d.tf, start, end, now); err != nil {
				if errors.Is(err, ErrReplayBusy) || errors.Is(err, ErrReplayCursorMissing) {
					log.Printf("gateway: replay requeue for workspace %d skipped: %v", d.id, err)
					continue
				}
				return err
			}
			continue
		}
		if !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
		if _, err := prepareReplayTestTx(ctx, tx, d.id, d.symbol, d.tf, now); err != nil {
			if errors.Is(err, ErrReplayBusy) || errors.Is(err, ErrReplayCursorMissing) || errors.Is(err, ErrReplayRunwayExhausted) {
				log.Printf("gateway: replay requeue for workspace %d skipped: %v", d.id, err)
				continue
			}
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

// burnReplayWindowTx permanently consumes a reserved 180-day historical
// window, even when its candidate is cancelled, failed, or manually activated.
func burnReplayWindowTx(ctx context.Context, tx pgx.Tx, testID int64, symbol, timeframe string, now time.Time) error {
	_, err := tx.Exec(ctx, `
		UPDATE replay_cursors rc
		SET replay_cursor_ts = GREATEST(rc.replay_cursor_ts, COALESCE(rt.last_bar_ts, rc.replay_cursor_ts)),
		    active_replay_test_id = CASE WHEN rc.active_replay_test_id = rt.id THEN NULL ELSE rc.active_replay_test_id END,
		    updated_at = $4
		FROM replay_tests rt
		WHERE rt.id = $1 AND rc.symbol = $2 AND rc.timeframe = $3`, testID, symbol, timeframe, now)
	return err
}

// EnsureActiveSlotHistoricalPaper queues the historical paper segment for
// active paper/live slots that do not have a non-cancelled replay test yet.
func (g *Gateway) EnsureActiveSlotHistoricalPaper(ctx context.Context, now time.Time) error {
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	rows, err := tx.Query(ctx, `
		SELECT w.id, c.instrument, c.broker_symbol, c.timeframe
		FROM workspaces w
		JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE w.status IN ('paper', 'live')
		  AND NOT EXISTS (
			SELECT 1 FROM replay_tests rt
			WHERE rt.workspace_id = w.id
			  AND rt.status IN ('running', 'passed', 'failed', 'timeout')
		  )
		ORDER BY w.id ASC`)
	if err != nil {
		return err
	}
	type slot struct {
		id                     int64
		instrument, symbol, tf string
	}
	var slots []slot
	for rows.Next() {
		var s slot
		if err := rows.Scan(&s.id, &s.instrument, &s.symbol, &s.tf); err != nil {
			rows.Close()
			return err
		}
		slots = append(slots, s)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return err
	}
	rows.Close()
	if len(slots) == 0 {
		return nil
	}
	for i := range slots {
		slots[i].symbol = g.resolveWorkspaceSymbol(ctx, tx, slots[i].instrument, slots[i].symbol)
	}
	for _, s := range slots {
		if _, err := prepareReplayTestTx(ctx, tx, s.id, s.symbol, s.tf, now); err != nil {
			if errors.Is(err, ErrReplayBusy) || errors.Is(err, ErrReplayCursorMissing) || errors.Is(err, ErrReplayRunwayExhausted) {
				log.Printf("gateway: historical paper for workspace %d skipped: %v", s.id, err)
				continue
			}
			return err
		}
	}
	return tx.Commit(ctx)
}
