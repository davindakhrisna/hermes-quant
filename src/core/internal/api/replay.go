package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"strconv"
	"sync"
	"time"

	"github.com/jackc/pgx/v5"
)

func (s *Server) activeSlots(w http.ResponseWriter, r *http.Request) {
	rows, err := s.pool.Query(r.Context(), `
		SELECT w.id, w.status, c.instrument, c.broker_symbol, c.timeframe,
		       c.session_start_utc, c.session_end_utc, c.target_wr, c.target_rr,
		       c.daily_dd_pct, c.strategy_family, c.params, w.paused_at IS NOT NULL,
		       w.pause_reason
		FROM workspaces w
		JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE w.status IN ('paper', 'live')
		ORDER BY CASE WHEN w.status = 'live' THEN 0 ELSE 1 END, c.instrument, w.id`)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0)
	for rows.Next() {
		var id int64
		var status, instrument, symbol, timeframe, start, end, family, pauseReason string
		var targetWR, targetRR, dailyDD float64
		var params []byte
		var paused bool
		if err := rows.Scan(&id, &status, &instrument, &symbol, &timeframe,
			&start, &end, &targetWR, &targetRR, &dailyDD, &family, &params,
			&paused, &pauseReason); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		trades := make([]map[string]any, 0, 500)
		if status == "live" {
			trows, err := s.pool.Query(r.Context(), `
				SELECT r_multiple, closed_at FROM (
					SELECT r_multiple, closed_at FROM trades
					WHERE workspace_id = $1 ORDER BY closed_at DESC LIMIT 500
				) recent ORDER BY closed_at ASC`, id)
			if err != nil {
				writeErr(w, http.StatusServiceUnavailable, err)
				return
			}
			for trows.Next() {
				var r float64
				var closed time.Time
				if err := trows.Scan(&r, &closed); err != nil {
					trows.Close()
					writeErr(w, http.StatusServiceUnavailable, err)
					return
				}
				trades = append(trades, map[string]any{
					"r_multiple": r, "closed_at": closed.UTC().Format(time.RFC3339),
				})
			}
			err = trows.Err()
			trows.Close()
			if err != nil {
				writeErr(w, http.StatusServiceUnavailable, err)
				return
			}
		} else {
			var trackID int64
			err := s.pool.QueryRow(r.Context(), `
				SELECT id FROM paper_tracks WHERE workspace_id = $1
				ORDER BY id DESC LIMIT 1`, id).Scan(&trackID)
			if err == nil {
				trows, err := s.pool.Query(r.Context(), `
					SELECT r_multiple, closed_at FROM (
						SELECT r_multiple, closed_at FROM paper_trades
						WHERE track_id = $1 ORDER BY closed_at DESC LIMIT 500
					) recent ORDER BY closed_at ASC`, trackID)
				if err != nil {
					writeErr(w, http.StatusServiceUnavailable, err)
					return
				}
				for trows.Next() {
					var r float64
					var closed time.Time
					if err := trows.Scan(&r, &closed); err != nil {
						trows.Close()
						writeErr(w, http.StatusServiceUnavailable, err)
						return
					}
					trades = append(trades, map[string]any{
						"r_multiple": r, "closed_at": closed.UTC().Format(time.RFC3339),
					})
				}
				err = trows.Err()
				trows.Close()
				if err != nil {
					writeErr(w, http.StatusServiceUnavailable, err)
					return
				}
			} else if !errors.Is(err, pgx.ErrNoRows) {
				writeErr(w, http.StatusServiceUnavailable, err)
				return
			}
		}
		out = append(out, map[string]any{
			"id": id, "status": status, "instrument": instrument,
			"symbol": symbol, "timeframe": timeframe,
			"session_start_utc": start, "session_end_utc": end,
			"target_wr": targetWR, "target_rr": targetRR, "daily_dd_pct": dailyDD,
			"strategy_family": family, "params": json.RawMessage(params),
			"paused": paused, "pause_reason": pauseReason,
			"workspace": map[string]any{
				"id": id, "instrument": instrument, "symbol": symbol,
				"timeframe": timeframe, "session_start_utc": start,
				"session_end_utc": end, "target_wr": targetWR, "target_rr": targetRR,
				"daily_dd_pct": dailyDD, "strategy_family": family,
				"params": json.RawMessage(params), "paused": paused,
				"pause_reason": pauseReason,
			},
			"trades": trades,
		})
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"slots": out})
}

type replayBarRow struct {
	TS     int64   `json:"ts"`
	Open   float64 `json:"open"`
	High   float64 `json:"high"`
	Low    float64 `json:"low"`
	Close  float64 `json:"close"`
	Volume int64   `json:"volume"`
}

func (s *Server) listReplayCursors(w http.ResponseWriter, r *http.Request) {
	rows, err := s.pool.Query(r.Context(), `
		SELECT symbol, timeframe, replay_cursor_ts, realtime_cursor_ts,
		       active_replay_test_id, updated_at
		FROM replay_cursors ORDER BY symbol, timeframe`)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0)
	for rows.Next() {
		var symbol, timeframe string
		var replayTs, realtimeTs, updatedAt time.Time
		var active *int64
		if err := rows.Scan(&symbol, &timeframe, &replayTs, &realtimeTs, &active, &updatedAt); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, map[string]any{
			"symbol": symbol, "timeframe": timeframe,
			"replay_cursor_ts":      replayTs.UTC().Format(time.RFC3339),
			"realtime_cursor_ts":    realtimeTs.UTC().Format(time.RFC3339),
			"active_replay_test_id": active,
			"updated_at":            updatedAt.UTC().Format(time.RFC3339),
		})
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"cursors": out})
}

var backfillState = struct {
	sync.Mutex
	running bool
	message string
}{}

type backfillDataset struct {
	Symbol    string `json:"symbol"`
	Timeframe string `json:"timeframe"`
}

func (s *Server) startReplayBackfill(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Datasets []backfillDataset `json:"datasets"`
	}
	if r.Body != nil {
		_ = json.NewDecoder(r.Body).Decode(&body)
	}
	if len(body.Datasets) == 0 {
		rows, err := s.pool.Query(r.Context(), `
			SELECT DISTINCT symbol, timeframe FROM bars ORDER BY symbol, timeframe`)
		if err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		for rows.Next() {
			var d backfillDataset
			if err := rows.Scan(&d.Symbol, &d.Timeframe); err != nil {
				rows.Close()
				writeErr(w, http.StatusServiceUnavailable, err)
				return
			}
			body.Datasets = append(body.Datasets, d)
		}
		if err := rows.Err(); err != nil {
			rows.Close()
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		rows.Close()
	}
	if len(body.Datasets) == 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: no datasets to backfill; provide datasets"))
		return
	}
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: broker bridge is not configured"))
		return
	}
	backfillState.Lock()
	if backfillState.running {
		backfillState.Unlock()
		writeErr(w, http.StatusConflict, errors.New("api: replay backfill already running"))
		return
	}
	backfillState.running = true
	backfillState.message = "started"
	backfillState.Unlock()

	datasets := append([]backfillDataset(nil), body.Datasets...)
	go func() {
		defer func() {
			backfillState.Lock()
			backfillState.running = false
			backfillState.Unlock()
		}()
		ctx, cancel := context.WithTimeout(context.Background(), 45*time.Minute)
		defer cancel()
		for _, d := range datasets {
			if err := s.backfillDataset(ctx, d.Symbol, d.Timeframe); err != nil {
				log.Printf("replay backfill %s/%s failed: %v", d.Symbol, d.Timeframe, err)
				backfillState.Lock()
				backfillState.message = fmt.Sprintf("%s/%s failed: %v", d.Symbol, d.Timeframe, err)
				backfillState.Unlock()
			}
		}
	}()
	writeJSON(w, http.StatusAccepted, map[string]any{
		"status": "started", "datasets": datasets,
	})
}

func (s *Server) backfillDataset(ctx context.Context, symbol, timeframe string) error {
	days := 1460
	if raw := os.Getenv("REPLAY_BACKFILL_DAYS"); raw != "" {
		if parsed, err := strconv.Atoi(raw); err == nil && parsed > 0 {
			days = parsed
		}
	}
	cutoff := time.Now().UTC().Add(-time.Duration(days) * 24 * time.Hour)
	const chunkSize = 5000
	const upsertSQL = `
		INSERT INTO bars (symbol, timeframe, ts, open, high, low, close, volume)
		VALUES ($1, $2, to_timestamp($3), $4, $5, $6, $7, $8)
		ON CONFLICT (symbol, timeframe, ts) DO UPDATE SET
		  open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low,
		  close = EXCLUDED.close, volume = EXCLUDED.volume`
	startPos := 1
	total := 0
	for chunk := 0; chunk < 200; chunk++ {
		bars, err := s.market.BarsFrom(ctx, symbol, timeframe, chunkSize, false, startPos)
		if err != nil {
			if total > 0 {
				log.Printf("replay backfill %s/%s stopped at available history (start_pos=%d): %v", symbol, timeframe, startPos, err)
				break
			}
			return fmt.Errorf("bridge chunk start_pos=%d: %w", startPos, err)
		}
		if len(bars) == 0 {
			break
		}
		batch := &pgx.Batch{}
		var oldest int64
		for i, b := range bars {
			if i == 0 || b.TS < oldest {
				oldest = b.TS
			}
			batch.Queue(upsertSQL, symbol, timeframe, b.TS, b.Open, b.High, b.Low, b.Close, b.Volume)
		}
		br := s.pool.SendBatch(ctx, batch)
		for range bars {
			if _, err := br.Exec(); err != nil {
				_ = br.Close()
				return err
			}
		}
		if err := br.Close(); err != nil {
			return err
		}
		total += len(bars)
		log.Printf("replay backfill %s/%s chunk=%d bars=%d oldest=%s", symbol, timeframe, chunk, len(bars), time.Unix(oldest, 0).UTC().Format(time.RFC3339))
		if time.Unix(oldest, 0).UTC().Before(cutoff) || len(bars) < chunkSize {
			break
		}
		startPos += len(bars)
	}
	var minTS, maxTS time.Time
	var count int
	if err := s.pool.QueryRow(ctx, `
		SELECT min(ts), max(ts), count(*) FROM bars WHERE symbol = $1 AND timeframe = $2`,
		symbol, timeframe).Scan(&minTS, &maxTS, &count); err != nil {
		return err
	}
	if count == 0 {
		return errors.New("no bars available after backfill")
	}
	// 1 year of research history before the 3-year replay runway; if the broker
	// has less depth, keep a 90-day research history before the replay cursor
	// (enough for M15/H1 research while leaving the remaining bars as replay).
	cursor := maxTS.Add(-3 * 365 * 24 * time.Hour)
	minResearch := minTS.Add(90 * 24 * time.Hour)
	if cursor.Before(minResearch) {
		cursor = minResearch.Truncate(time.Minute)
	}
	if !cursor.Before(maxTS) {
		return errors.New("insufficient bar history for replay cursor")
	}
	if _, err := s.pool.Exec(ctx, `
		INSERT INTO replay_cursors (symbol, timeframe, replay_cursor_ts, realtime_cursor_ts)
		VALUES ($1, $2, $3, $4)
		ON CONFLICT (symbol, timeframe) DO NOTHING`,
		symbol, timeframe, cursor, maxTS); err != nil {
		return err
	}
	log.Printf("replay backfill %s/%s done bars=%d range=%s..%s cursor=%s",
		symbol, timeframe, count,
		minTS.UTC().Format(time.RFC3339), maxTS.UTC().Format(time.RFC3339),
		cursor.UTC().Format(time.RFC3339))
	backfillState.Lock()
	backfillState.message = fmt.Sprintf("%s/%s ready: %d bars, cursor=%s", symbol, timeframe, count, cursor.UTC().Format(time.RFC3339))
	backfillState.Unlock()
	return nil
}

func parseEpochOrRFC3339(raw string) (time.Time, error) {
	if raw == "" {
		return time.Time{}, errors.New("timestamp is required")
	}
	if n, err := strconv.ParseInt(raw, 10, 64); err == nil {
		return time.Unix(n, 0).UTC(), nil
	}
	t, err := time.Parse(time.RFC3339, raw)
	if err != nil {
		return time.Time{}, fmt.Errorf("invalid timestamp %q", raw)
	}
	return t.UTC(), nil
}

func (s *Server) queryBarsRows(ctx context.Context, sql string, args ...any) ([]replayBarRow, error) {
	rows, err := s.pool.Query(ctx, sql, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := make([]replayBarRow, 0)
	for rows.Next() {
		var ts time.Time
		var b replayBarRow
		if err := rows.Scan(&ts, &b.Open, &b.High, &b.Low, &b.Close, &b.Volume); err != nil {
			return nil, err
		}
		b.TS = ts.Unix()
		out = append(out, b)
	}
	return out, rows.Err()
}

func (s *Server) replayBars(w http.ResponseWriter, r *http.Request) {
	symbol := r.URL.Query().Get("symbol")
	timeframe := r.URL.Query().Get("timeframe")
	if symbol == "" || timeframe == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: symbol and timeframe are required"))
		return
	}
	from, err := parseEpochOrRFC3339(r.URL.Query().Get("from"))
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	var to *time.Time
	if rawTo := r.URL.Query().Get("to"); rawTo != "" {
		parsed, err := parseEpochOrRFC3339(rawTo)
		if err != nil {
			writeErr(w, http.StatusBadRequest, err)
			return
		}
		to = &parsed
	}
	warmup := 2000
	if raw := r.URL.Query().Get("warmup"); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed < 0 || parsed > 5000 {
			writeErr(w, http.StatusBadRequest, errors.New("api: warmup must be 0..5000"))
			return
		}
		warmup = parsed
	}
	warmupRows, err := s.queryBarsRows(r.Context(), `
		SELECT ts, open, high, low, close, volume FROM (
			SELECT ts, open, high, low, close, volume FROM bars
			WHERE symbol = $1 AND timeframe = $2 AND ts <= $3
			ORDER BY ts DESC LIMIT $4
		) warm ORDER BY ts ASC`, symbol, timeframe, from, warmup)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	var rangeRows []replayBarRow
	if to != nil {
		rangeRows, err = s.queryBarsRows(r.Context(), `
			SELECT ts, open, high, low, close, volume FROM bars
			WHERE symbol = $1 AND timeframe = $2 AND ts > $3 AND ts <= $4
			ORDER BY ts ASC LIMIT 200000`, symbol, timeframe, from, *to)
	} else {
		rangeRows, err = s.queryBarsRows(r.Context(), `
			SELECT ts, open, high, low, close, volume FROM bars
			WHERE symbol = $1 AND timeframe = $2 AND ts > $3
			ORDER BY ts ASC LIMIT 200000`, symbol, timeframe, from)
	}
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	out := make([]replayBarRow, 0, len(warmupRows)+len(rangeRows))
	out = append(out, warmupRows...)
	out = append(out, rangeRows...)
	writeJSON(w, http.StatusOK, map[string]any{"symbol": symbol, "timeframe": timeframe, "bars": out})
}

func (s *Server) researchBars(w http.ResponseWriter, r *http.Request) {
	symbol := r.URL.Query().Get("symbol")
	timeframe := r.URL.Query().Get("timeframe")
	if symbol == "" || timeframe == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: symbol and timeframe are required"))
		return
	}
	limit := 1500
	if raw := r.URL.Query().Get("limit"); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed <= 0 || parsed > 5000 {
			writeErr(w, http.StatusBadRequest, errors.New("api: limit must be 1..5000"))
			return
		}
		limit = parsed
	}
	var cursor time.Time
	err := s.pool.QueryRow(r.Context(), `
		SELECT replay_cursor_ts FROM replay_cursors
		WHERE symbol = $1 AND timeframe = $2`, symbol, timeframe).Scan(&cursor)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeErr(w, http.StatusConflict, errors.New("api: replay cursor missing; run replay backfill first"))
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	rows, err := s.queryBarsRows(r.Context(), `
		SELECT ts, open, high, low, close, volume FROM (
			SELECT ts, open, high, low, close, volume FROM bars
			WHERE symbol = $1 AND timeframe = $2 AND ts <= $3
			ORDER BY ts DESC LIMIT $4
		) recent ORDER BY ts ASC`, symbol, timeframe, cursor, limit)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"symbol": symbol, "timeframe": timeframe,
		"cursor_ts": cursor.UTC().Format(time.RFC3339), "bars": rows,
	})
}

func (s *Server) listNewsEvents(w http.ResponseWriter, r *http.Request) {
	from, err := parseEpochOrRFC3339(r.URL.Query().Get("from"))
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	to, err := parseEpochOrRFC3339(r.URL.Query().Get("to"))
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	rows, err := s.pool.Query(r.Context(), `
		SELECT name, event_at, tier, source FROM news_events
		WHERE event_at >= $1 AND event_at <= $2 ORDER BY event_at ASC`, from, to)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0)
	for rows.Next() {
		var name, source string
		var at time.Time
		var tier int
		if err := rows.Scan(&name, &at, &tier, &source); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, map[string]any{
			"name": name, "event_at": at.UTC().Format(time.RFC3339),
			"ts": at.Unix(), "tier": tier, "source": source,
		})
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"events": out})
}

func (s *Server) newsCoverage(w http.ResponseWriter, r *http.Request) {
	from, err := parseEpochOrRFC3339(r.URL.Query().Get("from"))
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	to, err := parseEpochOrRFC3339(r.URL.Query().Get("to"))
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	var covered int
	if err := s.pool.QueryRow(r.Context(), `
		SELECT count(*) FROM news_calendar_coverage
		WHERE covered_from <= $1 AND covered_to >= $2`, from, to).Scan(&covered); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"covered": covered > 0,
		"from":    from.UTC().Format(time.RFC3339), "to": to.UTC().Format(time.RFC3339),
	})
}

func (s *Server) importNewsCalendar(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Source      string `json:"source"`
		CoveredFrom string `json:"covered_from"`
		CoveredTo   string `json:"covered_to"`
		Events      []struct {
			Name string `json:"name"`
			At   string `json:"at"`
			Tier int    `json:"tier"`
		} `json:"events"`
	}
	payload, err := io.ReadAll(r.Body)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if err := json.Unmarshal(payload, &body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	from, err := parseEpochOrRFC3339(body.CoveredFrom)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	to, err := parseEpochOrRFC3339(body.CoveredTo)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	tx, err := s.pool.Begin(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer func() { _ = tx.Rollback(r.Context()) }()
	inserted := 0
	for _, ev := range body.Events {
		at, err := parseEpochOrRFC3339(ev.At)
		if err != nil {
			writeErr(w, http.StatusBadRequest, err)
			return
		}
		if ev.Name == "" || ev.Tier < 1 || ev.Tier > 3 {
			continue
		}
		tag, err := tx.Exec(r.Context(), `
			INSERT INTO news_events (name, event_at, tier, source)
			VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING`,
			ev.Name, at, ev.Tier, body.Source)
		if err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		inserted += int(tag.RowsAffected())
	}
	if _, err := tx.Exec(r.Context(), `
		INSERT INTO news_calendar_coverage (source, covered_from, covered_to)
		VALUES ($1, $2, $3)`, body.Source, from, to); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := tx.Commit(r.Context()); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"inserted": inserted})
}
