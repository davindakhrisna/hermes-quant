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
		"UPDATE rsi_cycles SET created_workspace_id = NULL WHERE created_workspace_id = $1",
		"DELETE FROM proposals WHERE workspace_id = $1",
		"UPDATE proposals SET created_workspace_id = NULL WHERE created_workspace_id = $1",
		"DELETE FROM copilot_signals WHERE workspace_id = $1",
		"UPDATE replay_cursors rc SET replay_cursor_ts = GREATEST(rc.replay_cursor_ts, rt.window_end_ts), active_replay_test_id = NULL, updated_at = now() FROM replay_tests rt WHERE rt.workspace_id = $1 AND rt.status = 'running' AND rc.active_replay_test_id = rt.id",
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

func archiveWorkspaceTx(ctx context.Context, tx pgx.Tx, id int64, now time.Time) error {
	if err := recordWorkspaceLearningCardTx(ctx, tx, id); err != nil {
		return err
	}
	if err := stopWorkspacePaperTrackTx(ctx, tx, id, "stopped", now); err != nil {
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
		WHERE status = 'running' AND window_end_ts + interval '10 days' <= $1`, now)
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
			UPDATE replay_cursors rc
			SET replay_cursor_ts = GREATEST(rc.replay_cursor_ts, rt.window_end_ts),
			    active_replay_test_id = NULL, updated_at = $2
			FROM replay_tests rt
			WHERE rt.id = $1 AND rc.active_replay_test_id = rt.id`, e.testID, now); err != nil {
			_ = tx.Rollback(ctx)
			return err
		}
		if _, err := tx.Exec(ctx, `
			UPDATE replay_tests
			SET status = 'timeout', finished_at = $2,
			    reasons = '["insufficient_sample_180d"]'::jsonb,
			    error = 'replay test exceeded its 180-day window without verdict'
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

func thresholdsFromSnapshot(raw []byte) gate.Thresholds {
	t := gate.DefaultThresholds()
	var p ReplayProfile
	if len(raw) == 0 || json.Unmarshal(raw, &p) != nil {
		return t
	}
	if p.GateTargetTrades > 0 {
		t.TargetTrades = p.GateTargetTrades
	}
	t.MinExpectancy = p.GateMinExpectancyR
	if p.GateMinPF > 0 {
		t.MinProfitFactor = p.GateMinPF
	}
	if p.GateMaxDDR > 0 {
		t.MaxDrawdownR = p.GateMaxDDR
	}
	t.MinLast50 = p.GateMinLast50R
	return t
}

// TryAutoPromote consumes the best PASS replay candidate. A non-live
// instrument's candidate replaces that instrument's paper slot immediately;
// if the instrument is currently live it replaces live only after the account
// is flat. Parallel slots for other instruments are never disturbed.
func (g *Gateway) TryAutoPromote(ctx context.Context) (bool, error) {
	now := g.now().UTC()
	tx, err := g.pool.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var testID, candidateID int64
	var instrument string
	var snapshot []byte
	err = tx.QueryRow(ctx, `
		SELECT ft.id, ft.workspace_id, w.instrument, ft.profile_snapshot
		FROM replay_tests ft
		JOIN workspaces w ON w.id = ft.workspace_id
		WHERE ft.status = 'passed' AND w.status = 'draft'
		ORDER BY COALESCE((ft.metrics->>'expectancy_r')::double precision, -1e9) DESC,
		         ft.finished_at ASC NULLS LAST, ft.id ASC
		LIMIT 1
		FOR UPDATE OF w`).Scan(&testID, &candidateID, &instrument, &snapshot)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return false, nil
		}
		return false, err
	}

	rows, err := tx.Query(ctx, `SELECT r_multiple FROM replay_trades WHERE replay_test_id = $1 ORDER BY seq ASC`, testID)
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
	if verdict := gate.EvaluateWithThresholds(rs, thresholdsFromSnapshot(snapshot)); !verdict.Pass {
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

	// Locate the active slot for this instrument (if any), locking the live row
	// first to keep lock order consistent with Activate and PlaceIntent.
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

	if liveSameInstrument {
		var open int
		if err := tx.QueryRow(ctx, `SELECT count(*) FROM positions`).Scan(&open); err != nil {
			return false, err
		}
		if open > 0 {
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
		// If there is a live workspace for another instrument it stays live.
		// If the candidate's instrument has no live workspace it becomes the
		// instrument's persistent paper slot.
		if _, err := tx.Exec(ctx, `
			UPDATE workspaces SET status = 'paper', paused_at = NULL, pause_reason = '', archived_at = NULL
			WHERE id = $1`, candidateID); err != nil {
			return false, err
		}
	}

	// Archive other passed draft candidates for the same instrument so the slot
	// has a single winner; candidates for other instruments continue in parallel.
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
	var finishedSincePause int
	if err := tx.QueryRow(ctx, `
		SELECT count(*) FROM replay_tests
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
