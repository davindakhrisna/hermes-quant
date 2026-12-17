package gateway

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"time"

	"github.com/jackc/pgx/v5"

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
		"DELETE FROM rsi_cycles WHERE live_workspace_id = $1",
		"UPDATE rsi_cycles SET created_workspace_id = NULL WHERE created_workspace_id = $1",
		"DELETE FROM proposals WHERE workspace_id = $1",
		"UPDATE proposals SET created_workspace_id = NULL WHERE created_workspace_id = $1",
		"DELETE FROM copilot_signals WHERE workspace_id = $1",
		"DELETE FROM forward_trades WHERE forward_test_id IN (SELECT id FROM forward_tests WHERE workspace_id = $1)",
		"DELETE FROM forward_tests WHERE workspace_id = $1",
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
	rows, err = tx.Query(ctx, `SELECT status FROM forward_tests WHERE workspace_id = $1 ORDER BY id DESC LIMIT 4`, id)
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
		fmt.Sprintf("forward_tests=%v", forwardStatuses),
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

func archiveWorkspaceTx(ctx context.Context, tx pgx.Tx, id int64, now time.Time) error {
	if err := recordWorkspaceLearningCardTx(ctx, tx, id); err != nil {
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

// PauseLiveWorkspace blocks new entries on the active workspace. The caller
// flattens broker positions; even if that fails, no new risk can be placed.
func (g *Gateway) PauseLiveWorkspace(ctx context.Context, id int64, reason string) (bool, error) {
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
	if status != "live" {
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
		SELECT id, workspace_id FROM forward_tests
		WHERE status = 'running' AND deadline_at <= $1`, now)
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
		if _, err := tx.Exec(ctx, `
			UPDATE forward_tests
			SET status = 'timeout', finished_at = $2,
			    reasons = '["forward_timeout_60d"]'::jsonb,
			    error = 'forward test timed out after 60 days'
			WHERE id = $1 AND status = 'running'`, e.testID, now); err != nil {
			_ = tx.Rollback(ctx)
			return err
		}
		var status string
		err = tx.QueryRow(ctx, `SELECT status FROM workspaces WHERE id = $1 FOR UPDATE`, e.workspaceID).Scan(&status)
		if err == nil && (status == "draft" || status == "paper") {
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

// TryAutoPromote selects the best forward-test PASS among draft candidates and
// switches live when the account is flat. It is deterministic core logic.
func (g *Gateway) TryAutoPromote(ctx context.Context) (bool, error) {
	now := g.now().UTC()
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var testID, candidateID int64
	err = tx.QueryRow(ctx, `
		SELECT ft.id, ft.workspace_id
		FROM forward_tests ft
		JOIN workspaces w ON w.id = ft.workspace_id
		WHERE ft.status = 'passed' AND w.status IN ('draft', 'paper')
		ORDER BY COALESCE((ft.metrics->>'expectancy_r')::double precision, -1e9) DESC,
		         ft.finished_at ASC NULLS LAST, ft.id ASC
		LIMIT 1
		FOR UPDATE OF w`).Scan(&testID, &candidateID)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return false, nil
		}
		return false, err
	}

	// Recompute the gate from durable shadow trades before promoting.
	rows, err := tx.Query(ctx, `SELECT r_multiple FROM forward_trades WHERE forward_test_id = $1 ORDER BY seq ASC`, testID)
	if err != nil {
		return false, err
	}
	var rs []float64
	for rows.Next() {
		var r float64
		if err := rows.Scan(&r); err != nil {
			rows.Close()
			return false, err
		}
		rs = append(rs, r)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return false, err
	}
	rows.Close()
	if verdict := gate.Evaluate(rs); !verdict.Pass {
		if _, err := tx.Exec(ctx, `
			UPDATE forward_tests SET status = 'failed', finished_at = $2,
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
	// Check flat after locking the live row (same lock order as Activate and
	// PlaceIntent) so a concurrent fill cannot race promotion into archiving
	// a workspace that holds an open position.
	var open int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&open); err != nil {
		return false, err
	}
	if open > 0 {
		return false, nil
	}
	if hasLive {
		if err := archiveWorkspaceTx(ctx, tx, liveID, now); err != nil {
			return false, err
		}
	}

	// Parallel candidates: the winner is promoted and every other candidate is
	// cancelled and archived as failed trial history.
	if _, err := tx.Exec(ctx, `
		UPDATE forward_tests SET status = 'cancelled', finished_at = $2,
		       error = 'superseded by higher-scoring forward test'
		WHERE status = 'running'
		  AND workspace_id IN (SELECT id FROM workspaces WHERE status IN ('draft', 'paper') AND id <> $1)`,
		candidateID, now); err != nil {
		return false, err
	}
	if _, err := tx.Exec(ctx, `
		UPDATE forward_tests SET status = 'cancelled', finished_at = $2,
		       error = 'superseded by higher-scoring forward test'
		WHERE status = 'passed' AND workspace_id <> $1
		  AND workspace_id IN (SELECT id FROM workspaces WHERE status IN ('draft', 'paper'))`,
		candidateID, now); err != nil {
		return false, err
	}
	rows, err = tx.Query(ctx, `SELECT id FROM workspaces WHERE status IN ('draft', 'paper') AND id <> $1`, candidateID)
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
	if _, err := tx.Exec(ctx, `
		UPDATE workspaces SET status = 'live', paused_at = NULL, pause_reason = ''
		WHERE id = $1`, candidateID); err != nil {
		return false, err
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
		SELECT count(*) FROM forward_tests ft
		JOIN workspaces w ON w.id = ft.workspace_id
		WHERE ft.status = 'running' AND w.status IN ('draft', 'paper')`).Scan(&running); err != nil {
		return err
	}
	if running > 0 {
		return nil
	}
	var passed int
	if err := tx.QueryRow(ctx, `
		SELECT count(*) FROM forward_tests ft
		JOIN workspaces w ON w.id = ft.workspace_id
		WHERE ft.status = 'passed' AND w.status IN ('draft', 'paper')`).Scan(&passed); err != nil {
		return err
	}
	if passed > 0 {
		return nil
	}
	var finishedSincePause int
	if err := tx.QueryRow(ctx, `
		SELECT count(*) FROM forward_tests
		WHERE created_at >= $1 AND finished_at IS NOT NULL
		  AND status IN ('failed', 'timeout', 'cancelled')`, pausedAt).Scan(&finishedSincePause); err != nil {
		return err
	}
	if now.Sub(pausedAt) < ForwardTestDuration && finishedSincePause == 0 {
		return nil
	}
	if _, err := tx.Exec(ctx, `
		UPDATE workspaces SET paused_at = NULL, pause_reason = '' WHERE id = $1`, id); err != nil {
		return err
	}
	return tx.Commit(ctx)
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
