package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"

	"hermes-quant/core/internal/gate"
	"hermes-quant/core/internal/gateway"
)

func (s *Server) flattenAllPositions(ctx context.Context, reason string) (int, []string) {
	if s.market == nil {
		return 0, []string{"no broker connected"}
	}
	seen := make(map[string]bool)
	var tickets []string
	rows, err := s.pool.Query(ctx, "SELECT ticket FROM positions")
	if err != nil {
		return 0, []string{err.Error()}
	}
	for rows.Next() {
		var ticket string
		if err := rows.Scan(&ticket); err != nil {
			rows.Close()
			return 0, []string{err.Error()}
		}
		if !seen[ticket] {
			seen[ticket] = true
			tickets = append(tickets, ticket)
		}
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return 0, []string{err.Error()}
	}
	rows.Close()
	if brokerPos, berr := s.market.Positions(ctx); berr == nil {
		for _, p := range brokerPos {
			t := strconv.FormatInt(p.Ticket, 10)
			if !seen[t] {
				seen[t] = true
				tickets = append(tickets, t)
			}
		}
	}
	closed := 0
	errs := make([]string, 0)
	for _, ticket := range tickets {
		id, err := strconv.ParseInt(ticket, 10, 64)
		if err != nil {
			errs = append(errs, fmt.Sprintf("%s: invalid ticket", ticket))
			continue
		}
		price, err := s.market.Close(ctx, id)
		if err != nil {
			errs = append(errs, fmt.Sprintf("%s: %v", ticket, err))
			continue
		}
		if _, err := s.gw.RecordClose(ctx, ticket, price, reason); err != nil && !errors.Is(err, gateway.ErrNotFound) {
			errs = append(errs, fmt.Sprintf("%s: record close: %v", ticket, err))
			continue
		}
		closed++
	}
	return closed, errs
}

func (s *Server) rsiPause(w http.ResponseWriter, r *http.Request) {
	var body struct {
		WorkspaceID int64    `json:"workspace_id"`
		Reasons     []string `json:"reasons"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil || body.WorkspaceID <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: workspace_id and reasons are required"))
		return
	}
	reason := strings.Join(body.Reasons, "; ")
	if reason == "" {
		reason = "rsi trigger"
	}
	changed, err := s.gw.PauseLiveWorkspace(r.Context(), body.WorkspaceID, reason)
	if err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	closed, errs := s.flattenAllPositions(r.Context(), "rsi_pause_flatten")
	status := http.StatusOK
	if len(errs) > 0 {
		status = http.StatusBadGateway
	}
	writeJSON(w, status, map[string]any{
		"paused": true, "newly_paused": changed, "closed": closed, "errors": errs,
	})
}

func (s *Server) cloneWorkspace(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: invalid workspace id"))
		return
	}
	var body struct {
		Name string `json:"name"`
	}
	_ = json.NewDecoder(r.Body).Decode(&body)
	newID, err := s.gw.CloneWorkspace(r.Context(), id, body.Name, "dashboard")
	if err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{"id": newID, "status": "draft", "clone_of": id})
}

func (s *Server) listForwardTests(w http.ResponseWriter, r *http.Request) {
	statusFilter := r.URL.Query().Get("status")
	if statusFilter == "" {
		statusFilter = "running"
	}
	where := "ft.status = 'running' AND w.status IN ('draft', 'paper')"
	orderLimit := "ORDER BY ft.id ASC"
	if statusFilter != "running" {
		where = "1=1"
		orderLimit = "ORDER BY ft.id DESC LIMIT 100"
	}
	rows, err := s.pool.Query(r.Context(), fmt.Sprintf(`
		SELECT ft.id, ft.workspace_id, ft.status, ft.created_at, ft.start_bar_ts,
		       ft.deadline_at, ft.last_bar_ts, ft.metrics, ft.reasons, ft.error,
		       w.name, w.clone_of, c.instrument, c.broker_symbol, c.timeframe,
		       c.session_start_utc, c.session_end_utc, c.target_wr, c.target_rr,
		       c.daily_dd_pct, c.strategy_family, c.params
		FROM forward_tests ft
		JOIN workspaces w ON w.id = ft.workspace_id
		JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE %s %s`, where, orderLimit))
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0)
	for rows.Next() {
		var id, workspaceID int64
		var status, errorText, name, instrument, symbol, timeframe, start, end, family string
		var createdAt, startBarTs, deadlineAt time.Time
		var lastBarTs *time.Time
		var metricsJSON, reasonsJSON, paramsJSON []byte
		var cloneOf *int64
		var targetWR, targetRR, dailyDD float64
		if err := rows.Scan(
			&id, &workspaceID, &status, &createdAt, &startBarTs, &deadlineAt,
			&lastBarTs, &metricsJSON, &reasonsJSON, &errorText, &name, &cloneOf,
			&instrument, &symbol, &timeframe, &start, &end, &targetWR, &targetRR,
			&dailyDD, &family, &paramsJSON,
		); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		item := map[string]any{
			"id": id, "workspace_id": workspaceID, "status": status,
			"created_at": createdAt.UTC().Format(time.RFC3339),
			"start_bar_ts": startBarTs.UTC().Format(time.RFC3339),
			"deadline_at": deadlineAt.UTC().Format(time.RFC3339),
			"metrics": json.RawMessage(metricsJSON), "reasons": json.RawMessage(reasonsJSON),
			"error": errorText,
			"workspace": map[string]any{
				"id": workspaceID, "name": name, "clone_of": cloneOf,
				"instrument": instrument, "symbol": symbol, "timeframe": timeframe,
				"session_start_utc": start, "session_end_utc": end,
				"target_wr": targetWR, "target_rr": targetRR, "daily_dd_pct": dailyDD,
				"strategy_family": family, "params": json.RawMessage(paramsJSON),
			},
		}
		if lastBarTs != nil {
			item["last_bar_ts"] = lastBarTs.UTC().Format(time.RFC3339)
		}
		out = append(out, item)
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"forward_tests": out})
}

type forwardTradeInput struct {
	Symbol     string  `json:"symbol"`
	Side       string  `json:"side"`
	Volume     float64 `json:"volume"`
	OpenPrice  float64 `json:"open_price"`
	ClosePrice float64 `json:"close_price"`
	PnL        float64 `json:"pnl"`
	RMultiple  float64 `json:"r_multiple"`
	ExitReason string  `json:"exit_reason"`
	OpenedAt   int64   `json:"opened_at"`
	ClosedAt   int64   `json:"closed_at"`
}

func (s *Server) recordForwardTestResult(w http.ResponseWriter, r *http.Request) {
	testID, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || testID <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: invalid forward test id"))
		return
	}
	var body struct {
		Trades    []forwardTradeInput `json:"trades"`
		LastBarTs int64               `json:"last_bar_ts"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if len(body.Trades) > 5000 {
		writeErr(w, http.StatusBadRequest, errors.New("api: too many forward trades"))
		return
	}
	tx, err := s.pool.Begin(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer func() { _ = tx.Rollback(r.Context()) }()

	var status string
	var workspaceID int64
	if err := tx.QueryRow(r.Context(), `
		SELECT status, workspace_id FROM forward_tests WHERE id = $1 FOR UPDATE`, testID).
		Scan(&status, &workspaceID); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeErr(w, http.StatusNotFound, errors.New("api: forward test not found"))
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if status != "running" {
		writeErr(w, http.StatusConflict, errors.New("api: forward test is not running"))
		return
	}
	var wsStatus string
	if err := tx.QueryRow(r.Context(), `SELECT status FROM workspaces WHERE id = $1`, workspaceID).Scan(&wsStatus); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if wsStatus != "draft" && wsStatus != "paper" {
		writeErr(w, http.StatusConflict, errors.New("api: forward test workspace is not a draft"))
		return
	}
	if _, err := tx.Exec(r.Context(), `DELETE FROM forward_trades WHERE forward_test_id = $1`, testID); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	rs := make([]float64, 0, len(body.Trades))
	now := time.Now().UTC()
	for i, t := range body.Trades {
		if t.Side != "buy" && t.Side != "sell" {
			writeErr(w, http.StatusBadRequest, errors.New("api: forward trade side must be buy or sell"))
			return
		}
		if t.Symbol == "" || t.Volume <= 0 || t.OpenedAt <= 0 || t.ClosedAt <= 0 {
			writeErr(w, http.StatusBadRequest, errors.New("api: forward trade fields are required"))
			return
		}
		opened := time.Unix(t.OpenedAt, 0).UTC()
		closed := time.Unix(t.ClosedAt, 0).UTC()
		if closed.Before(opened) {
			closed = opened
		}
		if _, err := tx.Exec(r.Context(), `
			INSERT INTO forward_trades
				(forward_test_id, seq, symbol, side, volume, open_price, close_price,
				 pnl, r_multiple, exit_reason, opened_at, closed_at)
			VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)`,
			testID, i+1, t.Symbol, t.Side, t.Volume, t.OpenPrice, t.ClosePrice,
			t.PnL, t.RMultiple, t.ExitReason, opened, closed); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		rs = append(rs, t.RMultiple)
	}
	metrics := gate.Compute(rs)
	verdict := gate.Evaluate(rs)
	metricsJSON, _ := json.Marshal(metrics)
	reasonsJSON, _ := json.Marshal(verdict.Reasons)
	var lastBar *time.Time
	if body.LastBarTs > 0 {
		ts := time.Unix(body.LastBarTs, 0).UTC()
		lastBar = &ts
	}
	if _, err := tx.Exec(r.Context(), `
		UPDATE forward_tests
		SET metrics = $2, reasons = $3, last_bar_ts = COALESCE($4, last_bar_ts)
		WHERE id = $1`, testID, metricsJSON, reasonsJSON, lastBar); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if verdict.Pass {
		if _, err := tx.Exec(r.Context(), `
			UPDATE forward_tests SET status = 'passed', finished_at = $2, error = ''
			WHERE id = $1`, testID, now); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	if err := tx.Commit(r.Context()); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	promoted := false
	if verdict.Pass {
		promoted, _ = s.gw.TryAutoPromote(r.Context())
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"test_id": testID, "status": map[bool]string{true: "passed", false: "running"}[verdict.Pass],
		"metrics": metrics, "reasons": verdict.Reasons,
		"pass": verdict.Pass, "progress": verdict.Progress, "target": verdict.Target,
		"promoted": promoted,
	})
}
