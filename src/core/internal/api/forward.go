package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"math"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"

	"hermes-quant/core/internal/gate"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
)

func (s *Server) flattenAllPositions(ctx context.Context, reason string) (int, []string) {
	if s.market == nil {
		return 0, []string{"no broker connected"}
	}
	brokerPos, err := s.market.Positions(ctx)
	if err != nil {
		return 0, []string{fmt.Sprintf("broker positions unavailable: %v", err)}
	}
	seen := make(map[string]bool)
	var tickets []string
	for _, p := range brokerPos {
		t := strconv.FormatInt(p.Ticket, 10)
		if !seen[t] {
			seen[t] = true
			tickets = append(tickets, t)
		}
	}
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
		costs, cerr := s.market.PositionCosts(ctx, id, 7)
		if cerr != nil || !costs.HasExit {
			if cerr == nil {
				cerr = errors.New("closing deal not found")
			}
			errs = append(errs, fmt.Sprintf("%s: closing costs: %v", ticket, cerr))
			continue
		}
		if _, err := s.gw.RecordCloseWithCosts(ctx, ticket, price, reason,
			costs.Profit, costs.Commission, costs.Swap, true); err != nil {
			errs = append(errs, fmt.Sprintf("%s: record close: %v", ticket, err))
			continue
		}
		closed++
	}
	if s.mt5Instances != nil {
		for slug, msg := range s.mt5Instances.FanOutCloseAll(ctx) {
			errs = append(errs, fmt.Sprintf("mt5:%s: %s", slug, msg))
		}
	}
	return closed, errs
}

func (s *Server) requireBrokerFlat(ctx context.Context) error {
	if s.market == nil {
		return nil
	}
	positions, err := s.market.Positions(ctx)
	if err != nil {
		return fmt.Errorf("api: verify broker flatness: %w", err)
	}
	if len(positions) > 0 {
		return fmt.Errorf("%w: broker reports %d open position(s)", gateway.ErrNotFlat, len(positions))
	}
	return nil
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
	var status string
	if err := s.pool.QueryRow(r.Context(), `SELECT status FROM workspaces WHERE id = $1`, body.WorkspaceID).Scan(&status); err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	changed, err := s.gw.PauseWorkspace(r.Context(), body.WorkspaceID, reason)
	if err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	closed := 0
	errs := []string{}
	if status == "live" {
		closed, errs = s.flattenAllPositions(r.Context(), "rsi_pause_flatten")
	}
	code := http.StatusOK
	if len(errs) > 0 {
		code = http.StatusBadGateway
	}
	writeJSON(w, code, map[string]any{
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

func (s *Server) switchLive(w http.ResponseWriter, r *http.Request) {
	var body struct {
		WorkspaceID int64 `json:"workspace_id"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil || body.WorkspaceID <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: workspace_id is required"))
		return
	}
	var status string
	if err := s.pool.QueryRow(r.Context(), `SELECT status FROM workspaces WHERE id = $1`, body.WorkspaceID).Scan(&status); err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	if status == "archived" || status == "killed" {
		writeErr(w, http.StatusConflict, errors.New("api: archived or killed workspace cannot become live"))
		return
	}
	if status != "live" {
		result, err := s.gw.EvaluateWorkspaceGate(r.Context(), body.WorkspaceID)
		if err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		if !result.Verdict.Pass {
			writeErr(w, http.StatusConflict, errors.New("api: workspace gate is not passed; live activation requires a passing gate"))
			return
		}
	}
	// Switching live flattens the current live workspace first. Any close error
	// aborts the switch and leaves the old live workspace untouched.
	closed, errs := s.flattenAllPositions(r.Context(), "live_switch_flatten")
	if len(errs) > 0 {
		writeJSON(w, http.StatusBadGateway, map[string]any{
			"switched": false, "closed": closed, "errors": errs,
		})
		return
	}
	var open int
	if err := s.pool.QueryRow(r.Context(), `SELECT count(*) FROM positions`).Scan(&open); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if open > 0 {
		writeErr(w, http.StatusConflict, errors.New("api: account still has open positions after flatten"))
		return
	}
	if err := s.requireBrokerFlat(r.Context()); err != nil {
		code := http.StatusServiceUnavailable
		if errors.Is(err, gateway.ErrNotFlat) {
			code = http.StatusConflict
		}
		writeErr(w, code, err)
		return
	}
	var pending int
	if err := s.pool.QueryRow(r.Context(), `
		SELECT count(*) FROM intents WHERE state IN ('proposed', 'sent', 'unknown')`).Scan(&pending); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if pending > 0 {
		writeErr(w, http.StatusConflict, errors.New("api: account has pending/unknown intents; reconcile before switching live"))
		return
	}
	if err := s.gw.Activate(r.Context(), body.WorkspaceID); err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"switched": true, "workspace_id": body.WorkspaceID, "closed": closed,
	})
}

func (s *Server) listReplayTests(w http.ResponseWriter, r *http.Request) {
	statusFilter := r.URL.Query().Get("status")
	if statusFilter == "" {
		statusFilter = "running"
	}
	where := "rt.status = 'running' AND w.status IN ('draft', 'paper', 'live')"
	orderLimit := "ORDER BY rt.id ASC"
	if statusFilter != "running" {
		where = "1=1"
		orderLimit = "ORDER BY rt.id DESC LIMIT 100"
	}
	rows, err := s.pool.Query(r.Context(), fmt.Sprintf(`
		SELECT rt.id, rt.workspace_id, rt.status, rt.created_at, rt.start_bar_ts,
		       rt.window_end_ts, rt.last_bar_ts, rt.finished_at, rt.metrics, rt.reasons, rt.error,
		       rt.profile_snapshot, w.name, w.clone_of, w.status, c.instrument,
		       c.broker_symbol, c.timeframe, c.session_start_utc, c.session_end_utc,
		       c.target_wr, c.target_rr, c.daily_dd_pct, c.strategy_family, c.params
		FROM replay_tests rt
		JOIN workspaces w ON w.id = rt.workspace_id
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
		var status, errorText, wsStatus, name, instrument, symbol, timeframe, start, end, family string
		var createdAt, startBarTs, windowEndTs time.Time
		var lastBarTs, finishedAt *time.Time
		var metricsJSON, reasonsJSON, paramsJSON, profileJSON []byte
		var cloneOf *int64
		var targetWR, targetRR, dailyDD float64
		if err := rows.Scan(
			&id, &workspaceID, &status, &createdAt, &startBarTs, &windowEndTs,
			&lastBarTs, &finishedAt, &metricsJSON, &reasonsJSON, &errorText, &profileJSON,
			&name, &cloneOf, &wsStatus, &instrument, &symbol, &timeframe,
			&start, &end, &targetWR, &targetRR, &dailyDD, &family, &paramsJSON,
		); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		symbol = s.effectiveWorkspaceSymbol(r.Context(), instrument, symbol)
		item := map[string]any{
			"id": id, "workspace_id": workspaceID, "status": status,
			"created_at":    createdAt.UTC().Format(time.RFC3339),
			"start_bar_ts":  startBarTs.UTC().Format(time.RFC3339),
			"window_end_ts": windowEndTs.UTC().Format(time.RFC3339),
			"metrics":       json.RawMessage(metricsJSON),
			"reasons":       json.RawMessage(reasonsJSON),
			"error":         errorText,
			"profile":       json.RawMessage(profileJSON),
			"workspace": map[string]any{
				"id": workspaceID, "name": name, "clone_of": cloneOf,
				"status": wsStatus, "instrument": instrument, "symbol": symbol,
				"timeframe": timeframe, "session_start_utc": start,
				"session_end_utc": end, "target_wr": targetWR,
				"target_rr": targetRR, "daily_dd_pct": dailyDD,
				"strategy_family": family, "params": json.RawMessage(paramsJSON),
			},
		}
		if lastBarTs != nil {
			item["last_bar_ts"] = lastBarTs.UTC().Format(time.RFC3339)
		}
		if finishedAt != nil {
			item["finished_at"] = finishedAt.UTC().Format(time.RFC3339)
		}
		out = append(out, item)
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"replay_tests": out})
}

type tradeInput struct {
	Symbol         string  `json:"symbol"`
	Side           string  `json:"side"`
	OpenPrice      float64 `json:"open_price"`
	ClosePrice     float64 `json:"close_price"`
	RMultiple      float64 `json:"r_multiple"`
	GrossRMultiple float64 `json:"gross_r_multiple"`
	ExitReason     string  `json:"exit_reason"`
	OpenedAt       int64   `json:"opened_at"`
	ClosedAt       int64   `json:"closed_at"`
}

func thresholdsFromRawProfile(raw []byte) gate.Thresholds {
	return gate.ThresholdsFromProfile(raw)
}

func validateTradeInputs(trades []tradeInput) error {
	var prevClosedAt int64
	for _, tr := range trades {
		if math.IsNaN(tr.RMultiple) || math.IsInf(tr.RMultiple, 0) ||
			math.IsNaN(tr.GrossRMultiple) || math.IsInf(tr.GrossRMultiple, 0) {
			return errors.New("api: trade r_multiple must be finite")
		}
		if tr.OpenedAt <= 0 || tr.ClosedAt <= 0 || tr.ClosedAt < tr.OpenedAt {
			return errors.New("api: trade timestamps must be positive and ordered")
		}
		if prevClosedAt > 0 && tr.ClosedAt < prevClosedAt {
			return errors.New("api: trades must be ordered by closed_at")
		}
		prevClosedAt = tr.ClosedAt
		if math.IsNaN(tr.OpenPrice) || math.IsInf(tr.OpenPrice, 0) ||
			math.IsNaN(tr.ClosePrice) || math.IsInf(tr.ClosePrice, 0) ||
			tr.OpenPrice <= 0 || tr.ClosePrice <= 0 {
			return errors.New("api: trade prices must be finite and positive")
		}
		if tr.Side != "buy" && tr.Side != "sell" {
			return errors.New("api: trade side must be buy or sell")
		}
	}
	return nil
}

func (s *Server) resolveUnknownIntent(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: invalid intent id"))
		return
	}
	var body struct {
		ConfirmNoFill       bool   `json:"confirm_no_fill"`
		ConfirmFilledClosed bool   `json:"confirm_filled_closed"`
		Ticket              int64  `json:"ticket"`
		Note                string `json:"note"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.ConfirmNoFill == body.ConfirmFilledClosed {
		writeErr(w, http.StatusBadRequest, errors.New("api: set exactly one of confirm_no_fill or confirm_filled_closed to true after broker verification"))
		return
	}
	if strings.TrimSpace(body.Note) == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: resolution note is required"))
		return
	}
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: broker unavailable; cannot verify fill state"))
		return
	}
	brokerPositions, err := s.market.Positions(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, fmt.Errorf("api: broker verification failed: %w", err))
		return
	}
	if len(brokerPositions) > 0 {
		writeErr(w, http.StatusConflict, fmt.Errorf("api: broker reports %d open position(s); resolve-unknown requires flat broker", len(brokerPositions)))
		return
	}
	var intentCreated time.Time
	var intentPayload []byte
	if err := s.pool.QueryRow(r.Context(), `SELECT created_at, payload FROM intents WHERE id = $1`, id).Scan(&intentCreated, &intentPayload); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeErr(w, http.StatusNotFound, errors.New("api: intent not found"))
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if age := time.Since(intentCreated); age > 90*24*time.Hour {
		writeErr(w, http.StatusConflict, fmt.Errorf("api: intent is %s old; broker deal history cannot verify fill state", age.Round(time.Hour)))
		return
	}
	var intentData struct {
		Symbol string  `json:"symbol"`
		Side   string  `json:"side"`
		SL     float64 `json:"sl"`
	}
	if err := json.Unmarshal(intentPayload, &intentData); err != nil {
		writeErr(w, http.StatusUnprocessableEntity, fmt.Errorf("api: invalid intent payload: %w", err))
		return
	}
	days := int(time.Since(intentCreated).Hours()/24) + 2
	if days < 1 {
		days = 1
	}
	if days > 90 {
		days = 90
	}
	deals, err := s.market.Deals(r.Context(), days)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, fmt.Errorf("api: broker deal verification failed: %w", err))
		return
	}
	expectedType := 0
	switch strings.ToLower(strings.TrimSpace(intentData.Side)) {
	case "buy":
		expectedType = 0
	case "sell":
		expectedType = 1
	default:
		writeErr(w, http.StatusUnprocessableEntity, errors.New("api: intent payload has invalid side"))
		return
	}
	symbol := strings.TrimSpace(intentData.Symbol)
	if symbol == "" {
		writeErr(w, http.StatusUnprocessableEntity, errors.New("api: intent payload has no symbol"))
		return
	}

	recordedTickets := make(map[string]bool)
	fillRows, err := s.pool.Query(r.Context(), `SELECT ticket FROM fills UNION SELECT ticket FROM trades`)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	for fillRows.Next() {
		var t string
		if err := fillRows.Scan(&t); err != nil {
			fillRows.Close()
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		recordedTickets[strings.TrimSpace(t)] = true
	}
	if err := fillRows.Err(); err != nil {
		fillRows.Close()
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	fillRows.Close()

	windowStart := intentCreated.Unix() - 120
	windowEnd := intentCreated.Unix() + 1800
	var matchedEntries []market.Deal
	for _, deal := range deals {
		if !strings.EqualFold(strings.TrimSpace(deal.Symbol), symbol) {
			continue
		}
		if deal.Entry != 0 || deal.Type != expectedType {
			continue
		}
		if deal.Time > 0 && (deal.Time < windowStart || deal.Time > windowEnd) {
			continue
		}
		posKey := strconv.FormatInt(deal.Position, 10)
		ordKey := strconv.FormatInt(deal.Order, 10)
		if (deal.Position > 0 && recordedTickets[posKey]) || (deal.Order > 0 && recordedTickets[ordKey]) {
			continue
		}
		if body.Ticket > 0 && deal.Position != body.Ticket && deal.Order != body.Ticket && deal.Ticket != body.Ticket {
			continue
		}
		matchedEntries = append(matchedEntries, deal)
	}

	if body.ConfirmNoFill {
		if len(matchedEntries) > 0 {
			writeErr(w, http.StatusConflict, fmt.Errorf("api: broker deal #%d for %s %s exists; intent may have filled (use confirm_filled_closed if closed)", matchedEntries[0].Ticket, symbol, intentData.Side))
			return
		}
		if err := s.gw.ResolveUnknownIntent(r.Context(), id, body.Note); err != nil {
			code := statusFor(err)
			if errors.Is(err, gateway.ErrIntentNotUnknown) {
				code = http.StatusConflict
			}
			writeErr(w, code, err)
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"intent_id": id, "state": "rejected"})
		return
	}

	if len(matchedEntries) == 0 {
		writeErr(w, http.StatusConflict, fmt.Errorf("api: no unrecorded broker entry deal found for %s %s near intent time", symbol, intentData.Side))
		return
	}
	if len(matchedEntries) > 1 {
		writeErr(w, http.StatusConflict, fmt.Errorf("api: %d matching broker entry deals found for %s %s; specify ticket to disambiguate", len(matchedEntries), symbol, intentData.Side))
		return
	}
	entry := matchedEntries[0]
	posTicket := entry.Position
	if posTicket <= 0 {
		posTicket = entry.Order
	}
	costs := market.AggregatePositionCosts(deals, posTicket)
	if !costs.HasExit {
		writeErr(w, http.StatusConflict, fmt.Errorf("api: broker position #%d has no closing deal yet", posTicket))
		return
	}
	var closedAt time.Time
	for _, deal := range deals {
		if deal.Position == posTicket && (deal.Entry == 1 || deal.Entry == 2 || deal.Entry == 3) && deal.Time > 0 {
			ts := time.Unix(deal.Time, 0).UTC()
			if ts.After(closedAt) {
				closedAt = ts
			}
		}
	}
	openedAt := intentCreated.UTC()
	if entry.Time > 0 {
		openedAt = time.Unix(entry.Time, 0).UTC()
	}
	if closedAt.IsZero() {
		closedAt = time.Now().UTC()
	}
	tickSize, tickValue := 1.0, 1.0
	if info, serr := s.market.Symbol(r.Context(), symbol); serr == nil {
		if info.TickSize > 0 {
			tickSize = info.TickSize
		}
		if info.TickValue > 0 {
			tickValue = info.TickValue
		}
	}
	res, err := s.gw.ResolveUnknownIntentAsFilledClosed(r.Context(), id, body.Note, gateway.ReconciledClosedTrade{
		Ticket:     strconv.FormatInt(posTicket, 10),
		Symbol:     symbol,
		Side:       strings.ToLower(strings.TrimSpace(intentData.Side)),
		Volume:     entry.Volume,
		OpenPrice:  entry.Price,
		ClosePrice: costs.ExitPrice,
		InitialSL:  intentData.SL,
		TickSize:   tickSize,
		TickValue:  tickValue,
		Profit:     costs.Profit,
		Commission: costs.Commission,
		Swap:       costs.Swap,
		OpenedAt:   openedAt,
		ClosedAt:   closedAt,
		ExitReason: "reconciled-late-fill",
	})
	if err != nil {
		code := statusFor(err)
		if errors.Is(err, gateway.ErrIntentNotUnknown) {
			code = http.StatusConflict
		}
		writeErr(w, code, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"intent_id": id,
		"state":     "filled",
		"ticket":    res.Ticket,
		"pnl":       res.PnL,
		"r":         res.R,
	})
}

func (s *Server) recordReplayTestResult(w http.ResponseWriter, r *http.Request) {
	testID, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || testID <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: invalid replay test id"))
		return
	}
	var body struct {
		Trades    []tradeInput `json:"trades"`
		LastBarTs int64        `json:"last_bar_ts"`
		Complete  bool         `json:"complete"`
		Error     string       `json:"error"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if len(body.Trades) > 5000 {
		writeErr(w, http.StatusBadRequest, errors.New("api: too many replay trades"))
		return
	}
	if err := validateTradeInputs(body.Trades); err != nil {
		writeErr(w, http.StatusBadRequest, err)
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
	var profileSnapshot []byte
	var instrument, symbol, timeframe, sessionStart string
	err = tx.QueryRow(r.Context(), `
		SELECT rt.status, rt.workspace_id, rt.profile_snapshot,
		       c.instrument, c.broker_symbol, c.timeframe, c.session_start_utc
		FROM replay_tests rt
		JOIN workspace_configs c ON c.workspace_id = rt.workspace_id
		WHERE rt.id = $1 FOR UPDATE OF rt`, testID).Scan(
		&status, &workspaceID, &profileSnapshot, &instrument, &symbol, &timeframe, &sessionStart)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeErr(w, http.StatusNotFound, errors.New("api: replay test not found"))
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if status != "running" {
		writeErr(w, http.StatusConflict, errors.New("api: replay test is not running"))
		return
	}
	symbol = s.effectiveWorkspaceSymbolQ(r.Context(), tx, instrument, symbol)
	samples := make([]gate.Sample, 0, len(body.Trades))
	for _, tr := range body.Trades {
		samples = append(samples, gate.Sample{R: tr.RMultiple, ClosedAt: tr.ClosedAt})
	}
	if _, err := tx.Exec(r.Context(), `DELETE FROM replay_trades WHERE replay_test_id = $1`, testID); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	for seq, tr := range body.Trades {
		if _, err := tx.Exec(r.Context(), `
			INSERT INTO replay_trades
				(replay_test_id, seq, symbol, side, volume, open_price, close_price,
				 pnl, r_multiple, gross_r_multiple, exit_reason, opened_at, closed_at)
			VALUES ($1, $2, $3, $4, 1, $5, $6, 0, $7, $8, $9, to_timestamp($10), to_timestamp($11))`,
			testID, seq, symbol, tr.Side, tr.OpenPrice, tr.ClosePrice,
			tr.RMultiple, tr.GrossRMultiple, tr.ExitReason, tr.OpenedAt, tr.ClosedAt); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	metrics := gate.ComputeSamples(samples, sessionStart)
	thresholds := thresholdsFromRawProfile(profileSnapshot)
	metricsJSON, _ := json.Marshal(metrics)
	reasons := []string{}
	finalStatus := "running"
	if body.Complete {
		if body.Error != "" {
			finalStatus = "failed"
			reasons = []string{body.Error}
		} else if len(samples) < thresholds.TargetTrades {
			finalStatus = "failed"
			reasons = []string{fmt.Sprintf("insufficient_sample: got %d < target %d in 180d", len(samples), thresholds.TargetTrades)}
		} else {
			verdict := gate.EvaluateSamplesWithThresholds(samples, thresholds, sessionStart)
			reasons = verdict.Reasons
			if verdict.Pass {
				finalStatus = "passed"
			} else {
				finalStatus = "failed"
			}
		}
	}
	reasonsJSON, _ := json.Marshal(reasons)
	now := time.Now().UTC()
	var lastBar *time.Time
	if body.LastBarTs > 0 {
		t := time.Unix(body.LastBarTs, 0).UTC()
		lastBar = &t
	}
	if finalStatus == "running" {
		if _, err := tx.Exec(r.Context(), `
			UPDATE replay_tests
			SET metrics = $2, reasons = $3, last_bar_ts = COALESCE($4, last_bar_ts)
			WHERE id = $1`, testID, metricsJSON, reasonsJSON, lastBar); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	} else {
		if _, err := tx.Exec(r.Context(), `
			UPDATE replay_tests
			SET status = $2, metrics = $3, reasons = $4, last_bar_ts = COALESCE($5, last_bar_ts),
			    finished_at = $6, error = $7
			WHERE id = $1`, testID, finalStatus, metricsJSON, reasonsJSON, lastBar, now, body.Error); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		if _, err := tx.Exec(r.Context(), `
			UPDATE replay_cursors
			SET replay_cursor_ts = GREATEST(replay_cursor_ts, COALESCE($3, replay_cursor_ts)),
			    active_replay_test_id = CASE WHEN active_replay_test_id = $5 THEN NULL ELSE active_replay_test_id END,
			    updated_at = $4
			WHERE symbol = $1 AND timeframe = $2`,
			symbol, timeframe, lastBar, now, testID); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		if finalStatus == "failed" {
			if err := gateway.RecordReplayExecutionLearningTx(r.Context(), tx, workspaceID, testID, now); err != nil {
				writeErr(w, http.StatusServiceUnavailable, err)
				return
			}
		}
	}
	if err := tx.Commit(r.Context()); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	promoted := false
	var sideEffectErr error
	if finalStatus == "passed" {
		var promoteErr error
		promoted, promoteErr = s.gw.TryAutoPromote(r.Context())
		if promoteErr != nil {
			sideEffectErr = fmt.Errorf("auto-promote: %w", promoteErr)
		}
	} else if finalStatus == "failed" {
		var wsStatus string
		if err := s.pool.QueryRow(r.Context(), `SELECT status FROM workspaces WHERE id = $1`, workspaceID).Scan(&wsStatus); err != nil {
			if !errors.Is(err, pgx.ErrNoRows) {
				sideEffectErr = fmt.Errorf("load failed candidate workspace: %w", err)
			}
		} else if wsStatus == "draft" {
			if err := s.gw.ArchiveWorkspace(r.Context(), workspaceID, now); err != nil {
				sideEffectErr = fmt.Errorf("archive failed candidate: %w", err)
			}
		}
	}
	payload := map[string]any{
		"test_id": testID, "status": finalStatus, "metrics": metrics,
		"reasons": reasons, "pass": finalStatus == "passed",
		"progress": metrics.N, "target": thresholds.TargetTrades, "promoted": promoted,
	}
	if sideEffectErr != nil {
		log.Printf("api: replay test %d side effect failed: %v", testID, sideEffectErr)
		payload["error"] = sideEffectErr.Error()
		writeJSON(w, http.StatusServiceUnavailable, payload)
		return
	}
	writeJSON(w, http.StatusOK, payload)
}

func (s *Server) listPaperTracks(w http.ResponseWriter, r *http.Request) {
	rows, err := s.pool.Query(r.Context(), `
		SELECT pt.id, pt.workspace_id, pt.status, pt.start_bar_ts, pt.last_bar_ts,
		       pt.initial_equity, pt.equity, pt.profile_snapshot, pt.metrics,
		       pt.open_position,
		       w.status, w.paused_at IS NOT NULL, w.live_activated_at,
		       c.instrument, c.broker_symbol, c.timeframe,
		       c.session_start_utc, c.session_end_utc, c.target_wr, c.target_rr,
		       c.strategy_family, c.params
		FROM paper_tracks pt
		JOIN workspaces w ON w.id = pt.workspace_id
		JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE pt.status = 'running' AND w.status IN ('draft', 'paper', 'live')
		ORDER BY pt.id ASC`)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0)
	for rows.Next() {
		var id, workspaceID int64
		var status, wsStatus, instrument, symbol, timeframe, start, end, family string
		var startBarTs time.Time
		var lastBarTs *time.Time
		var liveActivated *time.Time
		var initialEquity, equity, targetWR, targetRR float64
		var profileJSON, metricsJSON, openPosJSON, paramsJSON []byte
		var paused bool
		if err := rows.Scan(&id, &workspaceID, &status, &startBarTs, &lastBarTs,
			&initialEquity, &equity, &profileJSON, &metricsJSON, &openPosJSON,
			&wsStatus, &paused, &liveActivated, &instrument, &symbol, &timeframe, &start, &end,
			&targetWR, &targetRR, &family, &paramsJSON); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		symbol = s.effectiveWorkspaceSymbol(r.Context(), instrument, symbol)
		item := map[string]any{
			"id": id, "workspace_id": workspaceID, "status": status,
			"start_bar_ts":   startBarTs.UTC().Format(time.RFC3339),
			"initial_equity": initialEquity, "equity": equity,
			"profile":       json.RawMessage(profileJSON),
			"metrics":       json.RawMessage(metricsJSON),
			"open_position": json.RawMessage(openPosJSON),
			"workspace": map[string]any{
				"id": workspaceID, "status": wsStatus, "paused": paused,
				"instrument": instrument, "symbol": symbol, "timeframe": timeframe,
				"session_start_utc": start, "session_end_utc": end,
				"target_wr": targetWR, "target_rr": targetRR,
				"strategy_family": family, "params": json.RawMessage(paramsJSON),
			},
		}
		if lastBarTs != nil {
			item["last_bar_ts"] = lastBarTs.UTC().Format(time.RFC3339)
		}
		if liveActivated != nil {
			item["live_activated_at"] = liveActivated.UTC().Format(time.RFC3339)
		}
		out = append(out, item)
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"paper_tracks": out})
}

func (s *Server) recordPaperTrackResult(w http.ResponseWriter, r *http.Request) {
	trackID, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || trackID <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: invalid paper track id"))
		return
	}
	var body struct {
		Trades       []tradeInput    `json:"trades"`
		LastBarTs    int64           `json:"last_bar_ts"`
		Equity       *float64        `json:"equity"`
		OpenPosition json.RawMessage `json:"open_position"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if len(body.Trades) > 5000 {
		writeErr(w, http.StatusBadRequest, errors.New("api: too many paper trades"))
		return
	}
	if err := validateTradeInputs(body.Trades); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	tx, err := s.pool.Begin(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer func() { _ = tx.Rollback(r.Context()) }()
	var instrument, symbol, timeframe, sessionStart string
	var initialEquity float64
	err = tx.QueryRow(r.Context(), `
		SELECT c.instrument, c.broker_symbol, c.timeframe, c.session_start_utc, pt.initial_equity
		FROM paper_tracks pt
		JOIN workspace_configs c ON c.workspace_id = pt.workspace_id
		WHERE pt.id = $1 AND pt.status = 'running'
		FOR UPDATE OF pt`, trackID).Scan(&instrument, &symbol, &timeframe, &sessionStart, &initialEquity)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeErr(w, http.StatusNotFound, errors.New("api: running paper track not found"))
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	symbol = s.effectiveWorkspaceSymbolQ(r.Context(), tx, instrument, symbol)
	samples := make([]gate.Sample, 0, len(body.Trades))
	for _, tr := range body.Trades {
		samples = append(samples, gate.Sample{R: tr.RMultiple, ClosedAt: tr.ClosedAt})
	}
	if _, err := tx.Exec(r.Context(), `DELETE FROM paper_trades WHERE track_id = $1`, trackID); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	for seq, tr := range body.Trades {
		if _, err := tx.Exec(r.Context(), `
			INSERT INTO paper_trades
				(track_id, seq, symbol, side, open_price, close_price, r_multiple,
				 gross_r_multiple, exit_reason, opened_at, closed_at)
			VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, to_timestamp($10), to_timestamp($11))`,
			trackID, seq, symbol, tr.Side, tr.OpenPrice, tr.ClosePrice,
			tr.RMultiple, tr.GrossRMultiple, tr.ExitReason, tr.OpenedAt, tr.ClosedAt); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	metrics := gate.ComputeSamples(samples, sessionStart)
	metricsJSON, _ := json.Marshal(metrics)
	equity := initialEquity
	if body.Equity != nil {
		equity = *body.Equity
	} else {
		equity = initialEquity * (1 + metrics.ExpectancyR*float64(metrics.N)*0.0025)
		if equity < 0 {
			equity = 0
		}
	}
	now := time.Now().UTC()
	var lastBar *time.Time
	if body.LastBarTs > 0 {
		t := time.Unix(body.LastBarTs, 0).UTC()
		lastBar = &t
	}
	openPos := body.OpenPosition
	if len(openPos) == 0 {
		openPos = json.RawMessage(`{}`)
	}
	if _, err := tx.Exec(r.Context(), `
		UPDATE paper_tracks
		SET metrics = $2, equity = $3, last_bar_ts = COALESCE($4, last_bar_ts),
		    open_position = $6, updated_at = $5
		WHERE id = $1`, trackID, metricsJSON, equity, lastBar, now, openPos); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if lastBar != nil {
		if _, err := tx.Exec(r.Context(), `
			UPDATE replay_cursors
			SET realtime_cursor_ts = GREATEST(realtime_cursor_ts, $3), updated_at = $4
			WHERE symbol = $1 AND timeframe = $2`, symbol, timeframe, *lastBar, now); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	if err := tx.Commit(r.Context()); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"track_id": trackID, "n": metrics.N, "equity": equity,
	})
}
