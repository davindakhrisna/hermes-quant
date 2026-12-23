package gateway

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"time"

	"github.com/jackc/pgx/v5"

	"hermes-quant/core/internal/canonical"
	"hermes-quant/core/internal/gate"
)

const (
	ForwardTestDuration  = 60 * 24 * time.Hour
	ArchivedHistoryLimit = 4
)

// PurgeWorkspaceTx removes every durable row owned by a non-live workspace.
// It is shared by manual deletion and archived-history retention.
func PurgeWorkspaceTx(ctx context.Context, tx pgx.Tx, id int64) error {
	cleanup := []string{
		"DELETE FROM postmortems WHERE workspace_id = $1 OR ticket IN (SELECT ticket FROM trades WHERE workspace_id = $1)",
		"UPDATE rsi_cycles SET created_workspace_id = NULL WHERE created_workspace_id = $1",
		"DELETE FROM proposals WHERE workspace_id = $1",
		"UPDATE proposals SET created_workspace_id = NULL WHERE created_workspace_id = $1",
		"DELETE FROM copilot_signals WHERE workspace_id = $1",
		"UPDATE replay_cursors rc SET replay_cursor_ts = GREATEST(rc.replay_cursor_ts, COALESCE(rt.last_bar_ts, rc.replay_cursor_ts)), active_replay_test_id = NULL, updated_at = now() FROM replay_tests rt WHERE rt.workspace_id = $1 AND rt.status = 'running' AND rc.active_replay_test_id = rt.id",
		"DELETE FROM paper_trades WHERE track_id IN (SELECT id FROM paper_tracks WHERE workspace_id = $1)",
		"DELETE FROM paper_tracks WHERE workspace_id = $1",
		"DELETE FROM replay_trades WHERE replay_test_id IN (SELECT id FROM replay_tests WHERE workspace_id = $1)",
		"DELETE FROM replay_tests WHERE workspace_id = $1",
		"DELETE FROM trades WHERE workspace_id = $1",
		"DELETE FROM fills WHERE intent_id IN (SELECT id FROM intents WHERE workspace_id = $1)",
		"DELETE FROM intents WHERE workspace_id = $1",
		"DELETE FROM workspace_configs WHERE workspace_id = $1",
		"UPDATE workspaces SET clone_of = NULL WHERE clone_of = $1",
		"DELETE FROM workspaces WHERE id = $1",
	}
	for _, stmt := range cleanup {
		if _, err := tx.Exec(ctx, stmt, id); err != nil {
			return err
		}
	}
	return nil
}

// recordWorkspaceLearningCardTx distils a workspace's live sample and forward
// tests into a falsification_lesson Knowledge Card before archived rows are
// deleted. Raw trade history may be pruned; the lesson survives RAG search.
func recordWorkspaceLearningCardTx(ctx context.Context, tx pgx.Tx, id int64) error {
	var name, status, instrument, symbol, timeframe, family string
	var params []byte
	err := tx.QueryRow(ctx, `
		SELECT w.name, w.status, c.instrument, c.broker_symbol, c.timeframe, c.strategy_family, c.params
		FROM workspaces w JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE w.id = $1`, id).Scan(&name, &status, &instrument, &symbol, &timeframe, &family, &params)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return nil
		}
		return err
	}
	symbol = canonical.WorkspaceBrokerSymbol(ctx, tx, instrument, symbol)

	rows, err := tx.Query(ctx, `SELECT r_multiple FROM trades WHERE workspace_id = $1 ORDER BY closed_at ASC`, id)
	if err != nil {
		return err
	}
	var rs []float64
	for rows.Next() {
		var r float64
		if err := rows.Scan(&r); err != nil {
			rows.Close()
			return err
		}
		rs = append(rs, r)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return err
	}
	rows.Close()
	metrics := gate.Compute(rs)
	winRate := 0.0
	if len(rs) > 0 {
		wins := 0
		for _, r := range rs {
			if r > 0 {
				wins++
			}
		}
		winRate = 100 * float64(wins) / float64(len(rs))
	}

	var forwardStatuses []string
	rows, err = tx.Query(ctx, `SELECT status FROM replay_tests WHERE workspace_id = $1 ORDER BY id DESC LIMIT 4`, id)
	if err != nil {
		return err
	}
	for rows.Next() {
		var st string
		if err := rows.Scan(&st); err != nil {
			rows.Close()
			return err
		}
		forwardStatuses = append(forwardStatuses, st)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return err
	}
	rows.Close()
	if len(forwardStatuses) == 0 {
		forwardStatuses = []string{"none"}
	}
	replayStatus := "none"
	replayMetrics := "{}"
	replayReasons := "[]"
	var latestReplayMetrics, latestReplayReasons []byte
	if err := tx.QueryRow(ctx, `
		SELECT status, metrics, reasons FROM replay_tests
		WHERE workspace_id = $1 ORDER BY id DESC LIMIT 1`, id).
		Scan(&replayStatus, &latestReplayMetrics, &latestReplayReasons); err == nil {
		replayMetrics = string(latestReplayMetrics)
		replayReasons = string(latestReplayReasons)
	} else if !errors.Is(err, pgx.ErrNoRows) {
		return err
	}

	verdict := "mixed"
	if metrics.N > 0 && metrics.ExpectancyR < 0 {
		verdict = "contradicted"
	} else if metrics.N >= gate.TargetTrades && metrics.ExpectancyR >= gate.MinExpectancy {
		verdict = "supported"
	}
	cardID := fmt.Sprintf("archive-ws-%d", id)
	sourceURL := fmt.Sprintf("quant://workspace/%d", id)
	title := fmt.Sprintf("Archived workspace #%d %s (%s %s %s)", id, name, family, symbol, timeframe)
	summary := fmt.Sprintf(
		"Retired %s workspace: n=%d, expectancy=%.3fR, PF=%.2f, maxDD=%.2fR, WR=%.1f%%, forward=%v.",
		status, metrics.N, metrics.ExpectancyR, metrics.ProfitFactor,
		metrics.MaxDrawdownR, winRate, forwardStatuses,
	)
	claims, _ := json.Marshal([]string{
		fmt.Sprintf("family=%s symbol=%s timeframe=%s instrument=%s", family, symbol, timeframe, instrument),
		fmt.Sprintf("live sample n=%d expectancy_r=%.4f profit_factor=%.3f max_dd_r=%.2f", metrics.N, metrics.ExpectancyR, metrics.ProfitFactor, metrics.MaxDrawdownR),
		fmt.Sprintf("replay_tests=%v", forwardStatuses),
		fmt.Sprintf("historical_paper status=%s metrics=%s reasons=%s", replayStatus, replayMetrics, replayReasons),
	})
	takeaways, _ := json.Marshal([]string{
		"Falsified or retired configurations are retained as falsification_lesson cards so future RSI drafts can avoid repeating them.",
	})
	boundaries, _ := json.Marshal([]string{
		"Archived workspace history is bounded to the four most recent archived workspaces; the raw rows are deleted after distilling this card.",
	})
	tickers := []string{instrument}
	tags := []string{"workspace/archived", family, status}
	_, err = tx.Exec(ctx, `
		INSERT INTO knowledge_cards
			(card_id, card_type, title, summary, tickers, tags, source_url, source_grade,
			 verdict, core_claims, fact_check, takeaways, boundaries, related_ids, published_at, status)
		VALUES ($1, 'falsification_lesson', $2, $3, $4, $5, $6, 'B', $7, $8, $9, $10, $11, $12, now(), 'active')
		ON CONFLICT DO NOTHING`,
		cardID, title, summary, tickers, tags, sourceURL, verdict,
		claims, []byte(`{}`), takeaways, boundaries, []string{},
	)
	return err
}

// RecordReplayExecutionLearningTx writes an execution-focused falsification
// lesson when a historical paper run fails. It reports runner diagnostics
// (cost drag vs strategy mismatch) without date-specific market claims or raw
// holdout trade exposure.
func RecordReplayExecutionLearningTx(ctx context.Context, tx pgx.Tx, workspaceID, replayTestID int64, now time.Time) error {
	var profileSnapshot, reasonsJSON []byte
	var name, instrument, symbol, timeframe, family string
	err := tx.QueryRow(ctx, `
		SELECT rt.profile_snapshot, rt.reasons, w.name, c.instrument,
		       c.broker_symbol, c.timeframe, c.strategy_family
		FROM replay_tests rt
		JOIN workspaces w ON w.id = rt.workspace_id
		JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE rt.id = $1 AND rt.workspace_id = $2`,
		replayTestID, workspaceID).Scan(
		&profileSnapshot, &reasonsJSON, &name, &instrument, &symbol, &timeframe, &family)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return nil
		}
		return err
	}
	symbol = canonical.WorkspaceBrokerSymbol(ctx, tx, instrument, symbol)
	rows, err := tx.Query(ctx, `
		SELECT r_multiple, gross_r_multiple, side FROM replay_trades
		WHERE replay_test_id = $1 ORDER BY seq ASC`, replayTestID)
	if err != nil {
		return err
	}
	var rs, grossRs []float64
	longs, shorts := 0, 0
	for rows.Next() {
		var r, grossR float64
		var side string
		if err := rows.Scan(&r, &grossR, &side); err != nil {
			rows.Close()
			return err
		}
		if grossR == 0 {
			grossR = r
		}
		rs = append(rs, r)
		grossRs = append(grossRs, grossR)
		if side == "buy" {
			longs++
		} else if side == "sell" {
			shorts++
		}
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return err
	}
	rows.Close()
	net := gate.Compute(rs)
	gross := gate.Compute(grossRs)
	th := thresholdsFromSnapshot(profileSnapshot)
	grossPass := gross.N >= th.TargetTrades &&
		gross.ExpectancyR >= th.MinExpectancy &&
		gross.ProfitFactor >= th.MinProfitFactor &&
		gross.MaxDrawdownR <= th.MaxDrawdownR &&
		gross.Last50Expectancy >= th.MinLast50
	class := "strategy_mismatch"
	if net.N < th.TargetTrades {
		class = "insufficient_sample"
	} else if grossPass {
		class = "operational_cost"
	}
	wins := 0
	for _, r := range rs {
		if r > 0 {
			wins++
		}
	}
	winRate := 0.0
	if len(rs) > 0 {
		winRate = 100 * float64(wins) / float64(len(rs))
	}
	streak, maxStreak := 0, 0
	for _, r := range rs {
		if r <= 0 {
			streak++
			if streak > maxStreak {
				maxStreak = streak
			}
		} else {
			streak = 0
		}
	}
	costDrag := gross.ExpectancyR - net.ExpectancyR
	reasonsText := string(reasonsJSON)
	if len(reasonsText) > 400 {
		reasonsText = reasonsText[:400] + "..."
	}
	verdict := "mixed"
	if class == "strategy_mismatch" {
		verdict = "contradicted"
	}
	cardID := fmt.Sprintf("exec-replay-%d", replayTestID)
	title := fmt.Sprintf("Execution diagnostics: %s %s %s historical paper failed", family, symbol, timeframe)
	summary := fmt.Sprintf(
		"Runner execution failure classified as %s: n=%d (long=%d short=%d, WR=%.1f%%), net E=%.4fR PF=%.3f maxDD=%.2fR last50=%.4fR; gross E=%.4fR PF=%.3f (cost drag=%.4fR/trade); max consecutive losses=%d. Gate reasons: %s.",
		class, net.N, longs, shorts, winRate, net.ExpectancyR, net.ProfitFactor,
		net.MaxDrawdownR, net.Last50Expectancy, gross.ExpectancyR,
		gross.ProfitFactor, costDrag, maxStreak, reasonsText)
	claims, _ := json.Marshal([]string{
		fmt.Sprintf("classification=%s", class),
		fmt.Sprintf("family=%s symbol=%s timeframe=%s instrument=%s", family, symbol, timeframe, instrument),
		fmt.Sprintf("net_sample n=%d expectancy_r=%.4f profit_factor=%.4f max_dd_r=%.4f last50_r=%.4f", net.N, net.ExpectancyR, net.ProfitFactor, net.MaxDrawdownR, net.Last50Expectancy),
		fmt.Sprintf("gross_sample n=%d expectancy_r=%.4f profit_factor=%.4f max_dd_r=%.4f last50_r=%.4f", gross.N, gross.ExpectancyR, gross.ProfitFactor, gross.MaxDrawdownR, gross.Last50Expectancy),
		fmt.Sprintf("execution_shape long=%d short=%d win_rate=%.2f max_consecutive_losses=%d cost_drag_r=%.4f", longs, shorts, winRate, maxStreak, costDrag),
		fmt.Sprintf("gate_reasons=%s", reasonsText),
	})
	takeaways := []string{"Diagnostics describe simulated runner execution behaviour, not date-specific market causality."}
	switch class {
	case "operational_cost":
		takeaways = append(takeaways, "Gross edge cleared the threshold but net failed after spread/commission/swap; treat as operational cost drag rather than automatic strategy replacement.")
	case "insufficient_sample":
		takeaways = append(takeaways, "Runner produced too few closed samples in the historical window; review trade frequency, aggressiveness, and session filters.")
	default:
		takeaways = append(takeaways, "Gross edge also failed or drawdown/streak risk is excessive; review aggressiveness, direction bias, and regime handling, then decide whether to modify or replace the strategy.")
	}
	takeawaysJSON, _ := json.Marshal(takeaways)
	boundaries, _ := json.Marshal([]string{
		"Execution diagnostics only; raw holdout bars and trade-by-trade data are not exposed through this card.",
	})
	tickers := []string{instrument}
	tags := []string{"workspace/execution-failure", family, class}
	sourceURL := fmt.Sprintf("quant://replay-test/%d", replayTestID)
	_, err = tx.Exec(ctx, `
		INSERT INTO knowledge_cards
			(card_id, card_type, title, summary, tickers, tags, source_url, source_grade,
			 verdict, core_claims, fact_check, takeaways, boundaries, related_ids, published_at, status)
		VALUES ($1, 'falsification_lesson', $2, $3, $4, $5, $6, 'B', $7, $8, $9, $10, $11, $12, $13, 'active')
		ON CONFLICT DO NOTHING`,
		cardID, title, summary, tickers, tags, sourceURL, verdict,
		claims, []byte(`{}`), takeawaysJSON, boundaries, []string{}, now)
	return err
}

func archiveWorkspaceTx(ctx context.Context, tx pgx.Tx, id int64, now time.Time) error {
	if err := recordWorkspaceLearningCardTx(ctx, tx, id); err != nil {
		return err
	}
	if err := stopWorkspacePaperTrackTx(ctx, tx, id, "stopped", now); err != nil {
		return err
	}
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
		SET status = 'cancelled', finished_at = $2, error = 'workspace_archived'
		WHERE workspace_id = $1 AND status = 'running'`, id, now); err != nil {
		return err
	}
	_, err := tx.Exec(ctx, `
		UPDATE workspaces
		SET status = 'archived', archived_at = $2, paused_at = NULL, pause_reason = ''
		WHERE id = $1`, id, now)
	return err
}

func pruneArchivedTx(ctx context.Context, tx pgx.Tx) error {
	rows, err := tx.Query(ctx, `
		SELECT id FROM workspaces
		WHERE status = 'archived'
		ORDER BY COALESCE(archived_at, created_at) DESC, id DESC
		OFFSET $1`, ArchivedHistoryLimit)
	if err != nil {
		return err
	}
	var stale []int64
	for rows.Next() {
		var id int64
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return err
		}
		stale = append(stale, id)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return err
	}
	rows.Close()
	for _, id := range stale {
		if err := recordWorkspaceLearningCardTx(ctx, tx, id); err != nil {
			return err
		}
		if err := PurgeWorkspaceTx(ctx, tx, id); err != nil {
			return err
		}
	}
	return nil
}

// RecordWorkspaceLearningTx exports the distiller for transactional deletes.
func RecordWorkspaceLearningTx(ctx context.Context, tx pgx.Tx, id int64) error {
	return recordWorkspaceLearningCardTx(ctx, tx, id)
}

// RecordWorkspaceLearning exports the distiller for manual deletes.
func (g *Gateway) RecordWorkspaceLearning(ctx context.Context, id int64) error {
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	if err := recordWorkspaceLearningCardTx(ctx, tx, id); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

// PauseLiveWorkspace is the live-only wrapper retained for callers/tests.
func (g *Gateway) PauseLiveWorkspace(ctx context.Context, id int64, reason string) (bool, error) {
	var status string
	if err := g.pool.QueryRow(ctx, `SELECT status FROM workspaces WHERE id = $1`, id).Scan(&status); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return false, ErrNotFound
		}
		return false, err
	}
	if status != "live" {
		return false, ErrWorkspaceStatus
	}
	return g.PauseWorkspace(ctx, id, reason)
}

// ArchiveWorkspace records a learning card and archives a failed candidate.
func (g *Gateway) ArchiveWorkspace(ctx context.Context, id int64, now time.Time) error {
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	if err := archiveWorkspaceTx(ctx, tx, id, now); err != nil {
		return err
	}
	if err := pruneArchivedTx(ctx, tx); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

// PauseWorkspace blocks new entries on an active draft/paper/live workspace.
// RSI uses it for every slot (paper tracks pause simulation; live flatten still
// closes broker positions in the API handler).
func (g *Gateway) PauseWorkspace(ctx context.Context, id int64, reason string) (bool, error) {
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	var status string
	var pausedAt *time.Time
	if err := tx.QueryRow(ctx, `SELECT status, paused_at FROM workspaces WHERE id = $1 FOR UPDATE`, id).
		Scan(&status, &pausedAt); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return false, ErrNotFound
		}
		return false, err
	}
	if status != "live" && status != "paper" && status != "draft" {
		return false, ErrWorkspaceStatus
	}
	already := pausedAt != nil
	if !already {
		if _, err := tx.Exec(ctx, `
			UPDATE workspaces SET paused_at = $2, pause_reason = $3 WHERE id = $1`,
			id, g.now().UTC(), reason); err != nil {
			return false, err
		}
	}
	if err := tx.Commit(ctx); err != nil {
		return false, err
	}
	return !already, nil
}

// TimeoutForwardTests expires running tests and archives their drafts as
// bounded failure history.
func (g *Gateway) timeoutForwardTests(ctx context.Context, now time.Time) error {
	rows, err := g.pool.Query(ctx, `
		SELECT id, workspace_id FROM replay_tests
		WHERE status = 'running'
		  AND COALESCE(last_bar_ts, created_at) < $1::timestamptz - interval '1 day'`, now)
	if err != nil {
		return err
	}
	type expired struct{ testID, workspaceID int64 }
	var list []expired
	for rows.Next() {
		var e expired
		if err := rows.Scan(&e.testID, &e.workspaceID); err != nil {
			rows.Close()
			return err
		}
		list = append(list, e)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return err
	}
	rows.Close()
	for _, e := range list {
		tx, err := g.pool.Begin(ctx)
		if err != nil {
			return err
		}
		tag, err := tx.Exec(ctx, `
			UPDATE replay_tests
			SET status = 'timeout', finished_at = $2,
			    reasons = '["replay_worker_stalled"]'::jsonb,
			    error = 'replay worker made no progress for 24 hours'
			WHERE id = $1 AND status = 'running'`, e.testID, now)
		if err != nil {
			_ = tx.Rollback(ctx)
			return err
		}
		if tag.RowsAffected() == 0 {
			_ = tx.Rollback(ctx)
			continue
		}
		if _, err := tx.Exec(ctx, `
			UPDATE replay_cursors rc
			SET replay_cursor_ts = GREATEST(rc.replay_cursor_ts, COALESCE(rt.last_bar_ts, rc.replay_cursor_ts)),
			    active_replay_test_id = NULL, updated_at = $2
			FROM replay_tests rt
			WHERE rt.id = $1 AND rc.active_replay_test_id = rt.id`, e.testID, now); err != nil {
			_ = tx.Rollback(ctx)
			return err
		}
		var status string
		err = tx.QueryRow(ctx, `SELECT status FROM workspaces WHERE id = $1 FOR UPDATE`, e.workspaceID).Scan(&status)
		if err == nil && status == "draft" {
			if err := archiveWorkspaceTx(ctx, tx, e.workspaceID, now); err != nil {
				_ = tx.Rollback(ctx)
				return err
			}
		} else if err != nil && !errors.Is(err, pgx.ErrNoRows) {
			_ = tx.Rollback(ctx)
			return err
		}
		if err := pruneArchivedTx(ctx, tx); err != nil {
			_ = tx.Rollback(ctx)
			return err
		}
		if err := tx.Commit(ctx); err != nil {
			return err
		}
	}
	return nil
}

func thresholdsFromSnapshot(raw []byte) gate.Thresholds {
	return gate.ThresholdsFromProfile(raw)
}

func autoLiveEligible(allowLive, halted bool, openPositions int, executionMode string) bool {
	return allowLive && !halted && openPositions == 0 && executionMode != "assist"
}

// TryAutoPromote consumes the best PASS replay candidate. A non-live
// instrument's candidate replaces that instrument's paper slot immediately;
// if the instrument is currently live it replaces live only after the account
// is flat. Parallel slots for other instruments are never disturbed.
type promotionCandidate struct {
	testID, workspaceID           int64
	instrument, symbol, timeframe string
	sessionStart                  string
	snapshot                      []byte
}

// TryAutoPromote consumes the best eligible PASS replay candidate. Candidates
// blocked on a live instrument with open positions or pending/unknown intents
// are skipped rather than starving lower-ranked parallel-instrument candidates.
func (g *Gateway) TryAutoPromote(ctx context.Context) (bool, error) {
	rows, err := g.pool.Query(ctx, `
		SELECT ft.id, ft.workspace_id, w.instrument, c.broker_symbol, c.timeframe, c.session_start_utc, ft.profile_snapshot
		FROM replay_tests ft
		JOIN workspaces w ON w.id = ft.workspace_id
		JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE ft.status = 'passed' AND w.status = 'draft'
		ORDER BY COALESCE((ft.metrics->>'expectancy_r')::double precision, -1e9) DESC,
		         ft.finished_at ASC NULLS LAST, ft.id ASC
		LIMIT 100`)
	if err != nil {
		return false, err
	}
	var candidates []promotionCandidate
	for rows.Next() {
		var c promotionCandidate
		if err := rows.Scan(&c.testID, &c.workspaceID, &c.instrument, &c.symbol, &c.timeframe, &c.sessionStart, &c.snapshot); err != nil {
			rows.Close()
			return false, err
		}
		candidates = append(candidates, c)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return false, err
	}
	rows.Close()
	if len(candidates) == 0 {
		return false, nil
	}
	now := g.now().UTC()
	for _, cand := range candidates {
		promoted, err := g.tryPromoteCandidate(ctx, cand.testID, now)
		if err != nil {
			return false, err
		}
		if promoted {
			return true, nil
		}
	}
	return false, nil
}

func (g *Gateway) tryPromoteCandidate(ctx context.Context, testID int64, now time.Time) (bool, error) {
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var candidateID int64
	var instrument, symbol, timeframe, sessionStart string
	var snapshot []byte
	err = tx.QueryRow(ctx, `
		SELECT ft.workspace_id, w.instrument, c.broker_symbol, c.timeframe, c.session_start_utc, ft.profile_snapshot
		FROM replay_tests ft
		JOIN workspaces w ON w.id = ft.workspace_id
		JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE ft.id = $1 AND ft.status = 'passed' AND w.status = 'draft'
		FOR UPDATE OF w, ft`, testID).
		Scan(&candidateID, &instrument, &symbol, &timeframe, &sessionStart, &snapshot)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return false, nil
		}
		return false, err
	}
	symbol = g.resolveWorkspaceSymbol(ctx, tx, instrument, symbol)

	rows, err := tx.Query(ctx, `
		SELECT r_multiple, closed_at FROM replay_trades
		WHERE replay_test_id = $1 ORDER BY closed_at ASC, seq ASC`, testID)
	if err != nil {
		return false, err
	}
	samples := make([]gate.Sample, 0, 64)
	for rows.Next() {
		var r float64
		var closedAt time.Time
		if err := rows.Scan(&r, &closedAt); err != nil {
			rows.Close()
			return false, err
		}
		samples = append(samples, gate.Sample{R: r, ClosedAt: closedAt.UTC().Unix()})
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return false, err
	}
	rows.Close()
	if verdict := gate.EvaluateSamplesWithThresholds(samples, thresholdsFromSnapshot(snapshot), sessionStart); !verdict.Pass {
		if _, err := tx.Exec(ctx, `
			UPDATE replay_tests SET status = 'failed', finished_at = $2,
			    reasons = $3, error = 'gate proof failed at promotion'
			WHERE id = $1`, testID, now, mustJSON(verdict.Reasons)); err != nil {
			return false, err
		}
		if err := archiveWorkspaceTx(ctx, tx, candidateID, now); err != nil {
			return false, err
		}
		if err := pruneArchivedTx(ctx, tx); err != nil {
			return false, err
		}
		if err := tx.Commit(ctx); err != nil {
			return false, err
		}
		return false, nil
	}

	var liveID int64
	hasLive := true
	err = tx.QueryRow(ctx, `SELECT id FROM workspaces WHERE status = 'live' FOR UPDATE`).Scan(&liveID)
	if errors.Is(err, pgx.ErrNoRows) {
		hasLive = false
	} else if err != nil {
		return false, err
	}
	liveSameInstrument := false
	if hasLive {
		var liveInstrument string
		if err := tx.QueryRow(ctx, `SELECT instrument FROM workspaces WHERE id = $1`, liveID).Scan(&liveInstrument); err != nil {
			return false, err
		}
		liveSameInstrument = liveInstrument == instrument
	}
	var slotID int64
	hasSlot := false
	err = tx.QueryRow(ctx, `
		SELECT id FROM workspaces
		WHERE instrument = $1 AND status = 'paper' AND id <> $2
		FOR UPDATE`, instrument, candidateID).Scan(&slotID)
	if err == nil {
		hasSlot = true
	} else if !errors.Is(err, pgx.ErrNoRows) {
		return false, err
	}
	brokerOpen, err := g.brokerPositionCount(ctx)
	if err != nil {
		return false, fmt.Errorf("gateway: verify broker flatness: %w", err)
	}

	if liveSameInstrument {
		var open, pending int
		if err := tx.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&open); err != nil {
			return false, err
		}
		if err := tx.QueryRow(ctx, `
			SELECT count(*) FROM intents WHERE state IN ('proposed', 'sent', 'unknown')`).Scan(&pending); err != nil {
			return false, err
		}
		if open > 0 || pending > 0 || brokerOpen > 0 {
			return false, nil
		}
		if err := archiveWorkspaceTx(ctx, tx, liveID, now); err != nil {
			return false, err
		}
		if _, err := tx.Exec(ctx, `
			UPDATE workspaces
			SET status = 'live', paused_at = NULL, pause_reason = '', archived_at = NULL,
			    live_activated_at = COALESCE(live_activated_at, $2)
			WHERE id = $1`, candidateID, now); err != nil {
			return false, err
		}
	} else {
		if hasSlot {
			if err := archiveWorkspaceTx(ctx, tx, slotID, now); err != nil {
				return false, err
			}
		}
		autoLive := false
		if !hasLive {
			var allowLive, halted bool
			var executionMode string
			var open, pending int
			if err := tx.QueryRow(ctx, `SELECT allow_live, execution_mode FROM account_guardrails WHERE account_id = 1`).Scan(&allowLive, &executionMode); err != nil {
				return false, err
			}
			if err := tx.QueryRow(ctx, `SELECT halted FROM accounts WHERE id = 1`).Scan(&halted); err != nil {
				return false, err
			}
			if err := tx.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&open); err != nil {
				return false, err
			}
			if err := tx.QueryRow(ctx, `
				SELECT count(*) FROM intents WHERE state IN ('proposed', 'sent', 'unknown')`).Scan(&pending); err != nil {
				return false, err
			}
			open += pending + brokerOpen
			autoLive = autoLiveEligible(allowLive, halted, open, executionMode)
		}
		if autoLive {
			if _, err := tx.Exec(ctx, `
				UPDATE workspaces
				SET status = 'live', paused_at = NULL, pause_reason = '', archived_at = NULL,
				    live_activated_at = COALESCE(live_activated_at, $2)
				WHERE id = $1`, candidateID, now); err != nil {
				return false, err
			}
		} else {
			if _, err := tx.Exec(ctx, `
				UPDATE workspaces SET status = 'paper', paused_at = NULL, pause_reason = '', archived_at = NULL
				WHERE id = $1`, candidateID); err != nil {
				return false, err
			}
		}
	}
	if err := startPaperTrackTx(ctx, tx, candidateID, symbol, timeframe, now); err != nil {
		return false, err
	}

	rows, err = tx.Query(ctx, `
		SELECT w.id FROM workspaces w
		WHERE w.status = 'draft' AND w.instrument = $1 AND w.id <> $2
		  AND EXISTS (SELECT 1 FROM replay_tests rt WHERE rt.workspace_id = w.id AND rt.status = 'passed')`,
		instrument, candidateID)
	if err != nil {
		return false, err
	}
	var losers []int64
	for rows.Next() {
		var id int64
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return false, err
		}
		losers = append(losers, id)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return false, err
	}
	rows.Close()
	for _, id := range losers {
		if err := archiveWorkspaceTx(ctx, tx, id, now); err != nil {
			return false, err
		}
	}
	if err := pruneArchivedTx(ctx, tx); err != nil {
		return false, err
	}
	if err := tx.Commit(ctx); err != nil {
		return false, err
	}
	return true, nil
}

// resumePausedLive restores the old live workspace after 60 days with no
// winning candidate so an outage of research cannot pause trading forever.
func (g *Gateway) resumePausedLive(ctx context.Context, now time.Time) error {
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	var id int64
	var pausedAt time.Time
	err = tx.QueryRow(ctx, `
		SELECT id, paused_at FROM workspaces
		WHERE status = 'live' AND paused_at IS NOT NULL
		FOR UPDATE`).Scan(&id, &pausedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil
	}
	if err != nil {
		return err
	}
	var running int
	if err := tx.QueryRow(ctx, `
		SELECT count(*) FROM replay_tests ft
		JOIN workspaces w ON w.id = ft.workspace_id
		WHERE ft.status = 'running' AND w.status IN ('draft', 'paper')`).Scan(&running); err != nil {
		return err
	}
	if running > 0 {
		return nil
	}
	var passed int
	if err := tx.QueryRow(ctx, `
		SELECT count(*) FROM replay_tests ft
		JOIN workspaces w ON w.id = ft.workspace_id
		WHERE ft.status = 'passed' AND w.status IN ('draft', 'paper')`).Scan(&passed); err != nil {
		return err
	}
	if passed > 0 {
		return nil
	}
	if !pauseAgeElapsed(now, pausedAt) {
		return nil
	}
	if _, err := tx.Exec(ctx, `
		UPDATE workspaces SET paused_at = NULL, pause_reason = '' WHERE id = $1`, id); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

func pauseAgeElapsed(now, pausedAt time.Time) bool {
	if pausedAt.IsZero() {
		return false
	}
	return now.Sub(pausedAt) >= ForwardTestDuration
}

func mustJSON(v any) []byte {
	b, err := json.Marshal(v)
	if err != nil {
		return []byte("[]")
	}
	return b
}

// RunForwardLifecycle expires timed-out tests, promotes the best PASS, and
// resumes a paused live workspace when research produces no winner in time.
func (g *Gateway) RunForwardLifecycle(ctx context.Context, interval time.Duration) {
	tick := func() {
		now := g.now().UTC()
		if err := g.timeoutForwardTests(ctx, now); err != nil {
			log.Printf("gateway: forward timeout: %v", err)
		}
		if seeded, err := g.EnsureDefaultPaperSlots(ctx); err != nil {
			if !errors.Is(err, ErrDefaultSlotsPending) {
				log.Printf("gateway: default paper slots: %v", err)
			}
		} else if seeded > 0 {
			log.Printf("gateway: seeded %d default paper slots", seeded)
		}
		if err := g.EnsureActiveSlotHistoricalPaper(ctx, now); err != nil {
			log.Printf("gateway: historical paper queue: %v", err)
		}
		if promoted, err := g.TryAutoPromote(ctx); err != nil {
			log.Printf("gateway: auto-promote: %v", err)
		} else if promoted {
			log.Printf("gateway: auto-promoted best forward-test candidate")
		}
		if err := g.resumePausedLive(ctx, now); err != nil {
			log.Printf("gateway: resume paused live: %v", err)
		}
	}
	tick()
	t := time.NewTicker(interval)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			tick()
		}
	}
}
