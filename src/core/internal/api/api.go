package api

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/account"
	"hermes-quant/core/internal/canonical"
	"hermes-quant/core/internal/gate"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/mt5instances"
	"hermes-quant/core/internal/recon"
	"hermes-quant/core/internal/risk"
	"hermes-quant/core/internal/sizing"
)

type Server struct {
	gw           *gateway.Gateway
	pool         *pgxpool.Pool
	market       *market.Client
	syncFn       func(context.Context) error
	mt5Instances *mt5instances.Service
	adminToken   string
}

func New(gw *gateway.Gateway, pool *pgxpool.Pool, marketClient *market.Client, syncFn func(context.Context) error) http.Handler {
	return NewWithMT5(gw, pool, marketClient, syncFn, nil)
}

func NewWithMT5(gw *gateway.Gateway, pool *pgxpool.Pool, marketClient *market.Client, syncFn func(context.Context) error, mt5Svc *mt5instances.Service) http.Handler {
	s := &Server{
		gw:           gw,
		pool:         pool,
		market:       marketClient,
		syncFn:       syncFn,
		mt5Instances: mt5Svc,
		adminToken:   os.Getenv("CORE_ADMIN_TOKEN"),
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", s.health)
	mux.HandleFunc("GET /readyz", s.ready)
	mux.HandleFunc("GET /api/state", s.state)
	mux.HandleFunc("GET /api/pnl", s.pnl)
	mux.HandleFunc("GET /api/bars", s.bars)
	mux.HandleFunc("GET /api/trades", s.trades)
	mux.HandleFunc("GET /api/gate", s.gateVerdict)
	mux.HandleFunc("GET /api/postmortems", s.postmortems)
	mux.HandleFunc("POST /api/postmortems", s.recordPostmortem)
	mux.HandleFunc("GET /api/settings", s.settings)
	mux.HandleFunc("POST /api/settings/live", s.adminOnly(s.setLive))
	mux.HandleFunc("POST /api/settings/guardrails", s.adminOnly(s.updateGuardrails))
	mux.HandleFunc("GET /api/account/viability", s.accountViability)
	mux.HandleFunc("GET /api/copilot/signals", s.listCopilotSignals)
	mux.HandleFunc("POST /api/copilot/signals", s.createCopilotSignal)
	mux.HandleFunc("POST /api/copilot/signals/{id}/ack", s.adminOnly(s.decideCopilotSignal("acknowledged")))
	mux.HandleFunc("POST /api/copilot/signals/{id}/dismiss", s.adminOnly(s.decideCopilotSignal("dismissed")))
	mux.HandleFunc("GET /api/copilot/whatsapp", s.getWhatsAppConfig)
	mux.HandleFunc("GET /api/copilot/whatsapp/runtime", s.getWhatsAppRuntime)
	mux.HandleFunc("POST /api/copilot/whatsapp", s.adminOnly(s.saveWhatsAppConfig))
	mux.HandleFunc("POST /api/copilot/whatsapp/verify", s.adminOnly(s.markWhatsAppVerified))
	mux.HandleFunc("POST /api/notifications", s.createNotification)
	mux.HandleFunc("POST /api/notifications/claim", s.claimNotification)
	mux.HandleFunc("POST /api/notifications/{id}/ack", s.ackNotification)
	mux.HandleFunc("GET /api/notifications", s.listNotifications)
	mux.HandleFunc("GET /api/equity-curve", s.equityCurve)
	mux.HandleFunc("GET /api/workspace", s.workspace)
	mux.HandleFunc("GET /api/symbol", s.symbol)
	mux.HandleFunc("GET /api/price", s.price)
	mux.HandleFunc("GET /api/canonical-symbols", s.canonicalSymbols)
	mux.HandleFunc("POST /api/canonical-symbols/refresh", s.adminOnly(s.refreshCanonicalSymbols))
	mux.HandleFunc("POST /api/canonical-symbols/{canonical}", s.adminOnly(s.setCanonicalSymbol))
	mux.HandleFunc("GET /api/broker", s.brokerStatus)
	mux.HandleFunc("POST /api/broker/settings", s.adminOnly(s.updateBrokerSettings))
	mux.HandleFunc("GET /api/mt5/instances", s.listMT5Instances)
	mux.HandleFunc("POST /api/mt5/instances", s.adminOnly(s.createMT5Instance))
	mux.HandleFunc("PATCH /api/mt5/instances/{slug}", s.adminOnly(s.updateMT5Instance))
	mux.HandleFunc("DELETE /api/mt5/instances/{slug}", s.adminOnly(s.deleteMT5Instance))
	mux.HandleFunc("POST /api/mt5/instances/{slug}/restart", s.adminOnly(s.restartMT5Instance))
	mux.HandleFunc("POST /api/mt5/instances/{slug}/health-check", s.adminOnly(s.healthCheckMT5Instance))
	mux.HandleFunc("GET /api/mt5/executions", s.listMT5Executions)
	mux.HandleFunc("GET /api/positions", s.positions)
	mux.HandleFunc("GET /api/deals", s.deals)
	mux.HandleFunc("GET /api/reconciliation", s.reconciliation)
	mux.HandleFunc("GET /api/metrics", s.metrics)
	mux.HandleFunc("GET /api/workspaces", s.listWorkspaces)
	mux.HandleFunc("GET /api/slots", s.activeSlots)
	mux.HandleFunc("POST /api/workspaces", s.createWorkspace)
	mux.HandleFunc("POST /api/workspaces/{id}/activate", s.adminOnly(s.activate))
	mux.HandleFunc("POST /api/workspaces/{id}/clone", s.adminOnly(s.cloneWorkspace))
	mux.HandleFunc("POST /api/workspaces/{id}/trade-window", s.adminOnly(s.updateTradeWindow))
	mux.HandleFunc("DELETE /api/workspaces/{id}", s.adminOnly(s.deleteWorkspace))
	mux.HandleFunc("GET /api/replay-tests", s.listReplayTests)
	mux.HandleFunc("POST /api/replay-tests/{id}/result", s.recordReplayTestResult)
	mux.HandleFunc("GET /api/paper-tracks", s.listPaperTracks)
	mux.HandleFunc("POST /api/paper-tracks/{id}/result", s.recordPaperTrackResult)
	mux.HandleFunc("GET /api/replay/cursors", s.listReplayCursors)
	mux.HandleFunc("POST /api/replay/backfill", s.adminOnly(s.startReplayBackfill))
	mux.HandleFunc("GET /api/replay/bars", s.replayBars)
	mux.HandleFunc("GET /api/research/bars", s.researchBars)
	mux.HandleFunc("GET /api/news/events", s.listNewsEvents)
	mux.HandleFunc("GET /api/news/coverage", s.newsCoverage)
	mux.HandleFunc("POST /api/news/calendar/import", s.adminOnly(s.importNewsCalendar))
	mux.HandleFunc("POST /api/live/switch", s.adminOnly(s.switchLive))
	mux.HandleFunc("POST /api/rsi/pause", s.rsiPause)
	mux.HandleFunc("GET /api/rsi/cycles", s.rsiCycles)
	mux.HandleFunc("POST /api/rsi/cycles", s.recordRsiCycle)
	mux.HandleFunc("POST /api/intents", s.intent)
	mux.HandleFunc("POST /api/intents/{id}/resolve-unknown", s.adminOnly(s.resolveUnknownIntent))
	mux.HandleFunc("POST /api/positions/{ticket}/close", s.closePosition)
	mux.HandleFunc("POST /api/positions/{ticket}/modify", s.modifyPosition)
	mux.HandleFunc("POST /api/positions/close-all", s.adminOnly(s.closeAllPositions))
	mux.HandleFunc("POST /api/halt", s.halt)
	mux.HandleFunc("POST /api/resume", s.resume)
	mux.HandleFunc("POST /api/accounts/sync", s.syncNow)
	mux.HandleFunc("GET /api/proposals", s.proposals)
	mux.HandleFunc("POST /api/proposals", s.createProposal)
	mux.HandleFunc("POST /api/proposals/{id}/promote", s.adminOnly(s.promoteProposal))
	mux.HandleFunc("POST /api/proposals/{id}/reject", s.adminOnly(s.rejectProposal))
	mux.HandleFunc("GET /api/macro/bias", s.getMacroBias)
	mux.HandleFunc("GET /api/macro/history", s.listMacroHistory)
	mux.HandleFunc("POST /api/macro/bias", s.recordMacroBias)
	mux.HandleFunc("GET /api/knowledge/cards", s.listKnowledgeCards)
	mux.HandleFunc("POST /api/knowledge/cards", s.upsertKnowledgeCard)
	mux.HandleFunc("GET /api/knowledge/cards/{id}", s.getKnowledgeCard)
	mux.HandleFunc("POST /api/knowledge/cards/{id}/retract", s.retractKnowledgeCard)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Body != nil {
			r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
		}
		mux.ServeHTTP(w, r)
	})
}

func (s *Server) checkAdmin(r *http.Request) bool {
	if s.adminToken == "" {
		return false
	}
	got := r.Header.Get("X-Admin-Token")
	return subtle.ConstantTimeCompare([]byte(got), []byte(s.adminToken)) == 1
}

func (s *Server) adminOnly(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if !s.checkAdmin(r) {
			writeErr(w, http.StatusForbidden, errors.New("api: admin token required for human-only action"))
			return
		}
		next(w, r)
	}
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(v); err != nil {
		log.Printf("api: encode response: %v", err)
	}
}

func writeErr(w http.ResponseWriter, status int, err error) {
	writeJSON(w, status, map[string]string{"error": err.Error()})
}

func intentHTTPStatus(state string) int {
	switch state {
	case "unknown":
		return http.StatusServiceUnavailable
	case "rejected":
		return http.StatusUnprocessableEntity
	default:
		return http.StatusOK
	}
}

func statusFor(err error) int {
	switch {
	case errors.Is(err, gateway.ErrNotFound):
		return http.StatusNotFound
	case errors.Is(err, gateway.ErrNoLiveWorkspace),
		errors.Is(err, gateway.ErrWorkspaceNotLive),
		errors.Is(err, gateway.ErrNotFlat),
		errors.Is(err, gateway.ErrIntentConflict),
		errors.Is(err, gateway.ErrDuplicateConfig),
		errors.Is(err, gateway.ErrGateNotPassed),
		errors.Is(err, gateway.ErrWorkspaceStatus),
		errors.Is(err, gateway.ErrReplayBusy),
		errors.Is(err, gateway.ErrReplayCursorMissing),
		errors.Is(err, gateway.ErrReplayRunwayExhausted):
		return http.StatusConflict
	case errors.Is(err, gateway.ErrInvalidConfig),
		errors.Is(err, gateway.ErrInvalidRequest):
		return http.StatusBadRequest
	default:
		return http.StatusServiceUnavailable
	}
}

func brokerRequestStatus(err error) int {
	if market.IsRejectedError(err) {
		return http.StatusBadRequest
	}
	return http.StatusServiceUnavailable
}

func (s *Server) health(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok", "service": "core"})
}

// ready proves the control plane can reach its database, not merely that the
// process is alive.
func (s *Server) ready(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
	defer cancel()
	if err := s.pool.Ping(ctx); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "ready", "service": "core"})
}

func (s *Server) state(w http.ResponseWriter, r *http.Request) {
	v, err := s.gw.State(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, v)
}

func (s *Server) pnl(w http.ResponseWriter, r *http.Request) {
	var trades int
	var net, expectancy, winRate float64
	err := s.pool.QueryRow(r.Context(), "SELECT count(*), COALESCE(sum(pnl), 0), COALESCE(avg(r_multiple), 0), COALESCE(100.0 * sum(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) / NULLIF(count(*), 0), 0) FROM trades").
		Scan(&trades, &net, &expectancy, &winRate)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"trades": trades, "net_pnl": net, "expectancy_r": expectancy, "win_rate": winRate,
	})
}

func (s *Server) bars(w http.ResponseWriter, r *http.Request) {
	symbol := r.URL.Query().Get("symbol")
	timeframe := r.URL.Query().Get("timeframe")
	if symbol == "" || timeframe == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: symbol and timeframe are required"))
		return
	}
	limit := 500
	if raw := r.URL.Query().Get("limit"); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed <= 0 || parsed > 20000 {
			writeErr(w, http.StatusBadRequest, errors.New("api: limit must be 1..20000"))
			return
		}
		limit = parsed
	}
	resolved, err := s.resolveSymbol(r.Context(), symbol)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	symbol = resolved
	if r.URL.Query().Get("include_forming") == "1" && s.market != nil {
		liveBars, berr := s.market.BarsOpts(r.Context(), symbol, timeframe, limit, true)
		if berr != nil {
			writeErr(w, http.StatusServiceUnavailable, berr)
			return
		}
		out := make([]map[string]any, 0, len(liveBars))
		for _, b := range liveBars {
			out = append(out, map[string]any{
				"ts": b.TS, "open": b.Open, "high": b.High,
				"low": b.Low, "close": b.Close, "volume": b.Volume,
			})
		}
		writeJSON(w, http.StatusOK, map[string]any{"bars": out})
		return
	}
	query := "SELECT ts, open, high, low, close, volume FROM (SELECT ts, open, high, low, close, volume FROM bars WHERE symbol = $1 AND timeframe = $2 ORDER BY ts DESC LIMIT $3) recent ORDER BY ts ASC"
	rows, err := s.pool.Query(r.Context(), query, symbol, timeframe, limit)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()

	out := make([]map[string]any, 0, limit)
	for rows.Next() {
		var ts time.Time
		var open, high, low, closePrice float64
		var volume int64
		if err := rows.Scan(&ts, &open, &high, &low, &closePrice, &volume); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, map[string]any{
			"ts": ts.Unix(), "open": open, "high": high, "low": low,
			"close": closePrice, "volume": volume,
		})
	}
	writeJSON(w, http.StatusOK, map[string]any{"symbol": symbol, "timeframe": timeframe, "bars": out})
}

func (s *Server) trades(w http.ResponseWriter, r *http.Request) {
	limit := 100
	if raw := r.URL.Query().Get("limit"); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed <= 0 || parsed > 1000 {
			writeErr(w, http.StatusBadRequest, errors.New("api: limit must be 1..1000"))
			return
		}
		limit = parsed
	}
	var (
		rows pgx.Rows
		err  error
	)
	scope := r.URL.Query().Get("scope")
	wsRaw := r.URL.Query().Get("workspace_id")
	switch {
	case wsRaw != "":
		wsID, parseErr := strconv.ParseInt(wsRaw, 10, 64)
		if parseErr != nil || wsID <= 0 {
			writeErr(w, http.StatusBadRequest, errors.New("api: invalid workspace_id"))
			return
		}
		rows, err = s.pool.Query(r.Context(), `
			SELECT ticket, symbol, side, volume, open_price, close_price, pnl, r_multiple, exit_reason, commission, swap, closed_at
			FROM trades WHERE workspace_id = $1 ORDER BY closed_at DESC LIMIT $2`, wsID, limit)
	case scope == "live":
		rows, err = s.pool.Query(r.Context(), `
			SELECT t.ticket, t.symbol, t.side, t.volume, t.open_price, t.close_price, t.pnl, t.r_multiple, t.exit_reason, t.commission, t.swap, t.closed_at
			FROM trades t JOIN workspaces w ON w.id = t.workspace_id
			WHERE w.status = 'live' ORDER BY t.closed_at DESC LIMIT $1`, limit)
	default:
		rows, err = s.pool.Query(r.Context(), `
			SELECT ticket, symbol, side, volume, open_price, close_price, pnl, r_multiple, exit_reason, commission, swap, closed_at
			FROM trades ORDER BY closed_at DESC LIMIT $1`, limit)
	}
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()

	out := make([]map[string]any, 0, limit)
	for rows.Next() {
		var ticket, symbol, side, reason string
		var volume, openPrice, closePrice, pnl, rMult, commission, swap float64
		var closed time.Time
		if err := rows.Scan(&ticket, &symbol, &side, &volume, &openPrice, &closePrice, &pnl, &rMult, &reason, &commission, &swap, &closed); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, map[string]any{
			"ticket": ticket, "symbol": symbol, "side": side, "volume": volume,
			"open_price": openPrice, "close_price": closePrice,
			"pnl": pnl, "r_multiple": rMult, "exit_reason": reason,
			"commission": commission, "swap": swap,
			"closed_at": closed.UTC().Format(time.RFC3339),
		})
	}
	writeJSON(w, http.StatusOK, map[string]any{"trades": out})
}

func (s *Server) halt(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Reason string `json:"reason"`
		Source string `json:"source"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.Reason == "" {
		body.Reason = "manual halt"
	}
	if body.Source == "" {
		body.Source = "api"
	}
	if err := account.HaltNow(r.Context(), s.pool, body.Reason, body.Source); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if s.market != nil {
		if s.gw != nil {
			if _, errs := s.flattenAllPositions(r.Context(), "halt:"+body.Source); len(errs) > 0 {
				writeErr(w, http.StatusServiceUnavailable, errors.New(strings.Join(errs, "; ")))
				return
			}
		} else if err := account.CloseAll(r.Context(), s.market); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "halted", "reason": body.Reason})
}

func resumeSourceAllowedWithoutAdmin(source string) bool {
	return strings.TrimSpace(source) == "news"
}

func (s *Server) resume(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Source string `json:"source"`
	}
	if r.Body != nil {
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil && !errors.Is(err, io.EOF) {
			writeErr(w, http.StatusBadRequest, fmt.Errorf("api: invalid resume payload: %w", err))
			return
		}
	}
	body.Source = strings.TrimSpace(body.Source)
	if !resumeSourceAllowedWithoutAdmin(body.Source) && !s.checkAdmin(r) {
		writeErr(w, http.StatusForbidden, errors.New("api: admin token required for global resume"))
		return
	}
	if err := account.ResumeNow(r.Context(), s.pool, body.Source); err != nil {
		status := http.StatusServiceUnavailable
		if errors.Is(err, account.ErrNotOwner) {
			status = http.StatusConflict
		}
		writeErr(w, status, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "resumed"})
}

func (s *Server) settings(w http.ResponseWriter, r *http.Request) {
	var allowLive, waVerified, noWeekendHolding, noOvernightHolding bool
	var profile, ddMode, executionMode, currency string
	var dailyDD, weeklyDD, killDD, maxRisk, profitTarget float64
	var initialEquity *float64
	var maxPositions, maxConsecLosses int
	var gateTargetTrades int
	var gateMinExpectancy, gateMinPF, gateMaxDDR, gateMinLast50 float64
	if err := s.pool.QueryRow(r.Context(), `
		SELECT g.allow_live, g.profile, g.dd_mode, g.execution_mode, g.daily_dd_pct, g.weekly_dd_pct,
		       g.kill_dd_pct, g.max_risk_pct, g.max_positions, g.max_consec_losses,
		       g.profit_target_pct, g.no_weekend_holding, g.no_overnight_holding,
		       g.gate_target_trades, g.gate_min_expectancy_r, g.gate_min_profit_factor,
		       g.gate_max_drawdown_r, g.gate_min_last50_r,
		       a.currency, a.initial_equity,
		       COALESCE((SELECT verified FROM whatsapp_config WHERE id = 1), false)
		FROM account_guardrails g
		JOIN accounts a ON a.id = g.account_id
		WHERE g.account_id = 1`).
		Scan(&allowLive, &profile, &ddMode, &executionMode, &dailyDD, &weeklyDD,
			&killDD, &maxRisk, &maxPositions, &maxConsecLosses,
			&profitTarget, &noWeekendHolding, &noOvernightHolding,
			&gateTargetTrades, &gateMinExpectancy, &gateMinPF,
			&gateMaxDDR, &gateMinLast50,
			&currency, &initialEquity, &waVerified); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	initEq := 0.0
	if initialEquity != nil {
		initEq = *initialEquity
	}
	now := time.Now().UTC()
	ws := risk.WeekendWindow(now)
	ds := risk.DailyCloseWindow(now)
	sw := risk.ScheduleWindow(now, risk.SchedulePolicy{
		NoWeekendHolding:   noWeekendHolding,
		NoOvernightHolding: noOvernightHolding,
	})
	mc := risk.MarketClosedStatus(now)
	presets := []AccountProfilePreset{
		accountProfilePresets["micro-cent"],
		accountProfilePresets["standard"],
		accountProfilePresets["prop-phase1"],
		accountProfilePresets["prop-phase2"],
		accountProfilePresets["prop-funded"],
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"allow_live": allowLive, "profile": profile, "dd_mode": ddMode,
		"execution_mode": executionMode, "whatsapp_verified": waVerified,
		"no_weekend_holding":      noWeekendHolding,
		"no_overnight_holding":    noOvernightHolding,
		"weekend_block_entry":     noWeekendHolding && ws.BlockEntry,
		"weekend_should_flatten":  noWeekendHolding && ws.ShouldFlatten,
		"daily_block_entry":       noOvernightHolding && ds.BlockEntry,
		"daily_should_flatten":    noOvernightHolding && ds.ShouldFlatten,
		"schedule_block_entry":    sw.BlockEntry,
		"schedule_should_flatten": sw.ShouldFlatten,
		"schedule_flatten_reason": sw.FlattenReason,
		"market_closed":           mc.Closed,
		"market_closed_reason":    mc.Reason,
		"market_holiday_name":     mc.HolidayName,
		"market_holiday_kind":     mc.HolidayKind,
		"market_early_close_et":   mc.EarlyCloseET,
		"daily_dd_pct":            dailyDD, "weekly_dd_pct": weeklyDD, "kill_dd_pct": killDD,
		"max_risk_pct": maxRisk, "max_positions": maxPositions,
		"max_consec_losses": maxConsecLosses, "profit_target_pct": profitTarget,
		"gate_target_trades":     gateTargetTrades,
		"gate_min_expectancy_r":  gateMinExpectancy,
		"gate_min_profit_factor": gateMinPF,
		"gate_max_drawdown_r":    gateMaxDDR,
		"gate_min_last50_r":      gateMinLast50,
		"currency":               currency, "initial_equity": initEq, "presets": presets,
	})
}

func (s *Server) setLive(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Allow bool `json:"allow"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if _, err := s.pool.Exec(r.Context(), "UPDATE account_guardrails SET allow_live = $1, updated_at = now() WHERE account_id = 1", body.Allow); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"allow_live": body.Allow})
}

func (s *Server) workspace(w http.ResponseWriter, r *http.Request) {
	var id int64
	var instrument, symbol, timeframe, start, end, family string
	var targetWR, targetRR, dailyDD float64
	var params []byte
	var pausedAt *time.Time
	var pauseReason string
	err := s.pool.QueryRow(r.Context(), "SELECT w.id, c.instrument, c.broker_symbol, c.timeframe, c.session_start_utc, c.session_end_utc, c.target_wr, c.target_rr, c.daily_dd_pct, c.strategy_family, c.params, w.paused_at, w.pause_reason FROM workspace_configs c JOIN workspaces w ON w.id = c.workspace_id WHERE w.status = 'live'").
		Scan(&id, &instrument, &symbol, &timeframe, &start, &end, &targetWR, &targetRR, &dailyDD, &family, &params, &pausedAt, &pauseReason)
	if err != nil {
		writeErr(w, http.StatusNotFound, errors.New("api: no live workspace"))
		return
	}
	symbol = s.effectiveWorkspaceSymbol(r.Context(), instrument, symbol)
	since := account.TradingDayStart(start, time.Now().UTC())
	var entriesToday int
	if err := s.pool.QueryRow(r.Context(), `
		SELECT count(*) FROM intents
		WHERE workspace_id = $1 AND created_at >= $2
		  AND state IN ('proposed', 'sent', 'filled', 'unknown')`, id, since).Scan(&entriesToday); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"id": id, "instrument": instrument, "symbol": symbol, "timeframe": timeframe,
		"session_start_utc": start, "session_end_utc": end,
		"target_wr": targetWR, "target_rr": targetRR, "daily_dd_pct": dailyDD,
		"strategy_family": family, "params": json.RawMessage(params),
		"entries_today": entriesToday,
		"paused":        pausedAt != nil, "pause_reason": pauseReason,
	})
}

func (s *Server) positions(w http.ResponseWriter, r *http.Request) {
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: no broker connected"))
		return
	}
	positions, err := s.market.Positions(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	// Enrich live broker positions with persisted initial_sl and opened_at so
	// runner restarts preserve true 1R trailing/BE and max_hold_bars parity.
	if s.pool != nil && len(positions) > 0 {
		type posMeta struct {
			initialSL float64
			openedAt  time.Time
		}
		meta := make(map[string]posMeta, len(positions))
		rows, qerr := s.pool.Query(r.Context(), "SELECT ticket, COALESCE(initial_sl, sl), opened_at FROM positions")
		if qerr != nil {
			log.Printf("api: positions metadata unavailable: %v", qerr)
		} else {
			for rows.Next() {
				var t string
				var isl float64
				var oa time.Time
				if err := rows.Scan(&t, &isl, &oa); err != nil {
					log.Printf("api: positions metadata scan: %v", err)
					break
				}
				meta[t] = posMeta{initialSL: isl, openedAt: oa}
			}
			if err := rows.Err(); err != nil {
				log.Printf("api: positions metadata rows: %v", err)
			}
			rows.Close()
		}
		for i := range positions {
			if m, ok := meta[strconv.FormatInt(positions[i].Ticket, 10)]; ok {
				positions[i].InitialSL = m.initialSL
				positions[i].OpenedAt = m.openedAt.UTC().Format(time.RFC3339)
			}
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"positions": positions})
}

func (s *Server) price(w http.ResponseWriter, r *http.Request) {
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: no broker connected"))
		return
	}
	name := r.URL.Query().Get("name")
	if name == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: name is required"))
		return
	}
	resolved, err := s.resolveSymbol(r.Context(), name)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	tick, err := s.market.Price(r.Context(), resolved)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	writeJSON(w, http.StatusOK, tick)
}

func (s *Server) symbol(w http.ResponseWriter, r *http.Request) {
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: no broker connected"))
		return
	}
	name := r.URL.Query().Get("name")
	if name == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: name is required"))
		return
	}
	resolved, err := s.resolveSymbol(r.Context(), name)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	info, err := s.market.Symbol(r.Context(), resolved)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	writeJSON(w, http.StatusOK, info)
}

func (s *Server) deals(w http.ResponseWriter, r *http.Request) {
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: no broker connected"))
		return
	}
	days := 7
	if raw := r.URL.Query().Get("days"); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed <= 0 || parsed > 90 {
			writeErr(w, http.StatusBadRequest, errors.New("api: days must be 1..90"))
			return
		}
		days = parsed
	}
	deals, err := s.market.Deals(r.Context(), days)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"deals": deals, "days": days})
}

func (s *Server) reconciliation(w http.ResponseWriter, r *http.Request) {
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: no broker connected"))
		return
	}
	rows, err := s.pool.Query(r.Context(), "SELECT ticket FROM fills WHERE created_at >= now() - interval '7 days' ORDER BY created_at DESC LIMIT 1000")
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	tickets := make([]string, 0, 256)
	for rows.Next() {
		var ticket string
		if err := rows.Scan(&ticket); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		tickets = append(tickets, ticket)
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	deals, err := s.market.Deals(r.Context(), 7)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, recon.Match(tickets, deals))
}

func (s *Server) closePosition(w http.ResponseWriter, r *http.Request) {
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: no broker connected"))
		return
	}
	ticket := r.PathValue("ticket")
	id, err := strconv.ParseInt(ticket, 10, 64)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	var exists bool
	if err := s.pool.QueryRow(r.Context(), "SELECT EXISTS (SELECT 1 FROM positions WHERE ticket = $1)", ticket).Scan(&exists); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if !exists {
		writeErr(w, http.StatusNotFound, errors.New("api: position not found"))
		return
	}
	price, err := s.market.Close(r.Context(), id)
	if err != nil {
		code := http.StatusServiceUnavailable
		if market.IsRejectedError(err) {
			code = http.StatusUnprocessableEntity
		}
		writeErr(w, code, err)
		return
	}
	costs, cerr := s.market.PositionCosts(r.Context(), id, 7)
	if cerr != nil || !costs.HasExit {
		if cerr == nil {
			cerr = errors.New("closing deal not found")
		}
		writeErr(w, http.StatusBadGateway, fmt.Errorf("api: closing costs unavailable for %s: %w", ticket, cerr))
		return
	}
	result, err := s.gw.RecordCloseWithCosts(r.Context(), ticket, price, "manual",
		costs.Profit, costs.Commission, costs.Swap, true)
	if err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	if s.mt5Instances != nil {
		go s.mt5Instances.FanOutClose(context.Background(), ticket)
	}
	writeJSON(w, http.StatusOK, result)
}

func (s *Server) modifyPosition(w http.ResponseWriter, r *http.Request) {
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: no broker connected"))
		return
	}
	ticket := r.PathValue("ticket")
	id, err := strconv.ParseInt(ticket, 10, 64)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	var body struct {
		SL *float64 `json:"sl"`
		TP *float64 `json:"tp"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.SL == nil && body.TP == nil {
		writeErr(w, http.StatusBadRequest, errors.New("api: sl or tp required"))
		return
	}
	var symbol, side string
	var openPrice, curSL, initialSL, curTP float64
	err = s.pool.QueryRow(r.Context(),
		"SELECT symbol, side, open_price, sl, COALESCE(initial_sl, sl), tp FROM positions WHERE ticket = $1", ticket).
		Scan(&symbol, &side, &openPrice, &curSL, &initialSL, &curTP)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeErr(w, http.StatusNotFound, errors.New("api: position not found"))
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	newSL, newTP := curSL, curTP
	if body.SL != nil {
		if *body.SL <= 0 {
			writeErr(w, http.StatusBadRequest, errors.New("api: stop loss must be positive"))
			return
		}
		// Never allow widening a stop loss (would bypass account_guardrails.max_risk_pct).
		if side == "buy" {
			if (curSL > 0 && *body.SL < curSL) || (initialSL > 0 && *body.SL < initialSL) {
				writeErr(w, http.StatusUnprocessableEntity, errors.New("api: stop loss modification must reduce or maintain risk"))
				return
			}
		} else {
			if (curSL > 0 && *body.SL > curSL) || (initialSL > 0 && *body.SL > initialSL) {
				writeErr(w, http.StatusUnprocessableEntity, errors.New("api: stop loss modification must reduce or maintain risk"))
				return
			}
		}
		newSL = *body.SL
	}
	if body.TP != nil {
		if *body.TP < 0 {
			writeErr(w, http.StatusBadRequest, errors.New("api: take profit must be non-negative"))
			return
		}
		newTP = *body.TP
	}
	tick, err := s.market.Price(r.Context(), symbol)
	if err != nil {
		writeErr(w, brokerRequestStatus(err), err)
		return
	}
	if err := checkQuote(tick, time.Now().UTC(), defaultQuoteMaxAge); err != nil {
		writeErr(w, http.StatusUnprocessableEntity, err)
		return
	}
	if side == "buy" {
		if newSL >= tick.Bid {
			writeErr(w, http.StatusBadRequest, errors.New("api: buy stop loss must be below current bid"))
			return
		}
		if newTP > 0 && newTP <= tick.Bid {
			writeErr(w, http.StatusBadRequest, errors.New("api: buy take profit must be above current bid"))
			return
		}
	} else {
		if newSL <= tick.Ask {
			writeErr(w, http.StatusBadRequest, errors.New("api: sell stop loss must be above current ask"))
			return
		}
		if newTP > 0 && newTP >= tick.Ask {
			writeErr(w, http.StatusBadRequest, errors.New("api: sell take profit must be below current ask"))
			return
		}
	}
	res, err := s.market.Modify(r.Context(), id, newSL, newTP)
	if err != nil {
		code := http.StatusServiceUnavailable
		if market.IsRejectedError(err) {
			code = http.StatusUnprocessableEntity
		}
		writeErr(w, code, err)
		return
	}
	if res.Retcode != 10009 {
		code := http.StatusServiceUnavailable
		if market.RetcodeDefinitelyRejected(res.Retcode) {
			code = http.StatusUnprocessableEntity
		}
		writeErr(w, code, fmt.Errorf("api: broker modify retcode %d (%s)", res.Retcode, res.Comment))
		return
	}
	if _, err := s.pool.Exec(r.Context(), "UPDATE positions SET sl = $1, tp = $2 WHERE ticket = $3", newSL, newTP, ticket); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if s.mt5Instances != nil {
		go s.mt5Instances.FanOutModify(context.Background(), ticket, openPrice, newSL, newTP)
	}
	writeJSON(w, http.StatusOK, map[string]any{"ticket": ticket, "sl": newSL, "initial_sl": initialSL, "tp": newTP})
}

func (s *Server) gateVerdict(w http.ResponseWriter, r *http.Request) {
	wsID := int64(0)
	if raw := r.URL.Query().Get("workspace_id"); raw != "" {
		parsed, err := strconv.ParseInt(raw, 10, 64)
		if err != nil || parsed <= 0 {
			writeErr(w, http.StatusBadRequest, errors.New("api: invalid workspace_id"))
			return
		}
		wsID = parsed
	} else if err := s.pool.QueryRow(r.Context(), `SELECT id FROM workspaces WHERE status = 'live' LIMIT 1`).Scan(&wsID); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			t := gate.DefaultThresholds()
			writeJSON(w, http.StatusOK, map[string]any{
				"pass": false, "reasons": []string{"no_live_workspace"},
				"metrics": gate.Compute(nil), "target": t.TargetTrades, "progress": 0,
				"sources": map[string]int{"historical_paper": 0, "paper": 0, "live": 0},
			})
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	result, err := s.gw.EvaluateWorkspaceGate(r.Context(), wsID)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	verdict := result.Verdict
	writeJSON(w, http.StatusOK, map[string]any{
		"pass": verdict.Pass, "reasons": verdict.Reasons,
		"metrics": verdict.Metrics, "target": verdict.Target,
		"progress": verdict.Progress, "sources": result.Sources,
	})
}

func (s *Server) syncNow(w http.ResponseWriter, r *http.Request) {
	if s.syncFn == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: account sync is not wired"))
		return
	}
	if err := s.syncFn(r.Context()); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "synced"})
}

func (s *Server) postmortems(w http.ResponseWriter, r *http.Request) {
	query := `
		SELECT p.ticket, p.category, p.pnl_r, p.rewrite_allowed, p.evidence, p.created_at,
		       COALESCE(t.workspace_id, 0)
		FROM postmortems p
		LEFT JOIN trades t ON t.ticket = p.ticket`
	if r.URL.Query().Get("all") != "1" {
		query += ` WHERE t.workspace_id = (SELECT id FROM workspaces WHERE status = 'live')`
	}
	query += ` ORDER BY p.created_at DESC LIMIT 200`
	rows, err := s.pool.Query(r.Context(), query)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0, 200)
	for rows.Next() {
		var ticket, category string
		var pnlR float64
		var rewrite bool
		var evidence []byte
		var created time.Time
		var workspaceID int64
		if err := rows.Scan(&ticket, &category, &pnlR, &rewrite, &evidence, &created, &workspaceID); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, map[string]any{
			"ticket": ticket, "category": category, "pnl_r": pnlR,
			"rewrite_allowed": rewrite, "evidence": json.RawMessage(evidence),
			"workspace_id": workspaceID,
			"created_at":   created.UTC().Format(time.RFC3339),
		})
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"postmortems": out})
}

func (s *Server) recordPostmortem(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Ticket         string          `json:"ticket"`
		Category       string          `json:"category"`
		PnLR           float64         `json:"pnl_r"`
		RewriteAllowed bool            `json:"rewrite_allowed"`
		Evidence       json.RawMessage `json:"evidence"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.Ticket == "" || body.Category == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: ticket and category are required"))
		return
	}
	if len(body.Evidence) == 0 {
		body.Evidence = json.RawMessage(`{}`)
	}
	if _, err := s.pool.Exec(r.Context(), `
		INSERT INTO postmortems (ticket, workspace_id, category, pnl_r, rewrite_allowed, evidence)
		VALUES ($1, (SELECT workspace_id FROM trades WHERE ticket = $1 LIMIT 1), $2, $3, $4, $5)
		ON CONFLICT (ticket) DO NOTHING`,
		body.Ticket, body.Category, body.PnLR, body.RewriteAllowed, body.Evidence); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "recorded"})
}

func (s *Server) proposals(w http.ResponseWriter, r *http.Request) {
	status := r.URL.Query().Get("status")
	query := "SELECT id, workspace_id, config, metrics, status, created_workspace_id, created_at FROM proposals"
	args := []any{}
	if status != "" {
		query += " WHERE status = $1"
		args = append(args, status)
	}
	query += " ORDER BY created_at DESC LIMIT 50"
	rows, err := s.pool.Query(r.Context(), query, args...)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0, 50)
	for rows.Next() {
		var id, workspaceID int64
		var config, metrics, state []byte
		var createdID *int64
		var created time.Time
		if err := rows.Scan(&id, &workspaceID, &config, &metrics, &state, &createdID, &created); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, map[string]any{
			"id": id, "workspace_id": workspaceID,
			"config": json.RawMessage(config), "metrics": json.RawMessage(metrics),
			"status": string(state), "created_workspace_id": createdID,
			"created_at": created.UTC().Format(time.RFC3339),
		})
	}
	writeJSON(w, http.StatusOK, map[string]any{"proposals": out})
}

func (s *Server) createProposal(w http.ResponseWriter, r *http.Request) {
	var body struct {
		WorkspaceID int64                   `json:"workspace_id"`
		Config      gateway.WorkspaceConfig `json:"config"`
		Metrics     json.RawMessage         `json:"metrics"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.WorkspaceID == 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: workspace_id is required"))
		return
	}
	if err := body.Config.Validate(); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	hash, err := body.Config.Hash()
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if len(body.Metrics) == 0 {
		body.Metrics = json.RawMessage(`{}`)
	}
	configJSON, err := json.Marshal(body.Config)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	var id int64
	err = s.pool.QueryRow(r.Context(), `
		INSERT INTO proposals (workspace_id, config, config_hash, metrics)
		VALUES ($1, $2, $3, $4)
		ON CONFLICT (workspace_id, config_hash) DO NOTHING
		RETURNING id`, body.WorkspaceID, configJSON, hash, body.Metrics).Scan(&id)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeJSON(w, http.StatusOK, map[string]string{"status": "exists"})
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": id, "status": "quarantined"})
}

func (s *Server) promoteProposal(w http.ResponseWriter, r *http.Request) {
	writeErr(w, http.StatusGone, errors.New("api: legacy proposal promotion removed; candidates must pass the forward-test pipeline"))
}

func (s *Server) rejectProposal(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	tag, err := s.pool.Exec(r.Context(), "UPDATE proposals SET status = 'rejected', decided_at = now() WHERE id = $1 AND status = 'quarantined'", id)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if tag.RowsAffected() == 0 {
		writeErr(w, http.StatusConflict, errors.New("api: proposal is not quarantined"))
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "rejected"})
}

func (s *Server) metrics(w http.ResponseWriter, r *http.Request) {
	var equity, dayPnL float64
	var halted bool
	var liveID *int64
	var positions, trades24h, quarantined, postmortems, migrations int
	var lastBar *time.Time

	if err := s.pool.QueryRow(r.Context(), "SELECT equity, day_pnl, halted FROM accounts WHERE id = 1").Scan(&equity, &dayPnL, &halted); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := s.pool.QueryRow(r.Context(), "SELECT id FROM workspaces WHERE status = 'live'").Scan(&liveID); err != nil && !errors.Is(err, pgx.ErrNoRows) {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := s.pool.QueryRow(r.Context(), "SELECT count(*) FROM positions").Scan(&positions); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := s.pool.QueryRow(r.Context(), "SELECT count(*) FROM trades WHERE closed_at > now() - interval '24 hours'").Scan(&trades24h); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := s.pool.QueryRow(r.Context(), "SELECT count(*) FROM proposals WHERE status = 'quarantined'").Scan(&quarantined); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := s.pool.QueryRow(r.Context(), "SELECT count(*) FROM postmortems").Scan(&postmortems); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := s.pool.QueryRow(r.Context(), "SELECT count(*) FROM schema_migrations").Scan(&migrations); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := s.pool.QueryRow(r.Context(), "SELECT max(ts) FROM bars").Scan(&lastBar); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	var dbConnections int
	if err := s.pool.QueryRow(r.Context(), "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()").Scan(&dbConnections); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}

	out := map[string]any{
		"equity": equity, "day_pnl": dayPnL, "halted": halted,
		"open_positions": positions, "trades_24h": trades24h,
		"proposals_quarantined": quarantined, "postmortems": postmortems,
		"migrations_applied": migrations, "db_connections": dbConnections,
	}
	if liveID != nil {
		out["live_workspace_id"] = *liveID
	}
	if lastBar != nil {
		out["last_bar_at"] = lastBar.UTC().Format(time.RFC3339)
	}
	writeJSON(w, http.StatusOK, out)
}

func (s *Server) listWorkspaces(w http.ResponseWriter, r *http.Request) {
	rows, err := s.pool.Query(r.Context(), `
		SELECT w.id, w.name, w.status, c.instrument, c.broker_symbol, c.timeframe, c.strategy_family,
		       c.daily_dd_pct, w.created_by, c.session_start_utc, c.session_end_utc,
		       c.target_wr, c.target_rr, c.params, w.paused_at IS NOT NULL, w.pause_reason, w.auto_generated
		FROM workspaces w JOIN workspace_configs c ON c.workspace_id = w.id
		WHERE w.status <> 'archived'
		ORDER BY w.id DESC LIMIT 100`)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0, 50)
	for rows.Next() {
		var id int64
		var name, status, instrument, symbol, timeframe, family, createdBy, start, end, pauseReason string
		var dailyDD, targetWR, targetRR float64
		var params []byte
		var paused, autoGenerated bool
		if err := rows.Scan(&id, &name, &status, &instrument, &symbol, &timeframe, &family,
			&dailyDD, &createdBy, &start, &end, &targetWR, &targetRR, &params, &paused, &pauseReason, &autoGenerated); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		symbol = s.effectiveWorkspaceSymbol(r.Context(), instrument, symbol)
		out = append(out, map[string]any{
			"id": id, "name": name, "status": status, "instrument": instrument,
			"symbol": symbol, "timeframe": timeframe, "strategy_family": family,
			"daily_dd_pct": dailyDD, "target_wr": targetWR, "target_rr": targetRR,
			"params": json.RawMessage(params), "created_by": createdBy,
			"session_start_utc": start, "session_end_utc": end,
			"paused": paused, "pause_reason": pauseReason, "auto_generated": autoGenerated,
		})
	}
	writeJSON(w, http.StatusOK, map[string]any{"workspaces": out})
}

func (s *Server) deleteWorkspace(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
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

	var status string
	if err := tx.QueryRow(r.Context(), "SELECT status FROM workspaces WHERE id = $1 FOR UPDATE", id).Scan(&status); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeErr(w, http.StatusNotFound, errors.New("api: workspace not found"))
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if status == "live" {
		writeErr(w, http.StatusConflict, errors.New("api: deactivate the live workspace before deleting it"))
		return
	}
	var openPositions int
	if err := tx.QueryRow(r.Context(), "SELECT count(*) FROM positions WHERE workspace_id = $1", id).Scan(&openPositions); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if openPositions > 0 {
		writeErr(w, http.StatusConflict, errors.New("api: close open positions before deleting workspace"))
		return
	}
	// Clean cascade delete of all history tied to this non-live workspace
	// (postmortems, RSI cycles, proposals, Co-Pilot signals, forward tests,
	// trades, fills, intents, config, and workspace row).
	if err := gateway.RecordWorkspaceLearningTx(r.Context(), tx, id); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := gateway.PurgeWorkspaceTx(r.Context(), tx, id); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := tx.Commit(r.Context()); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "deleted"})
}

func (s *Server) rsiCycles(w http.ResponseWriter, r *http.Request) {
	rows, err := s.pool.Query(r.Context(), `
		SELECT id, live_workspace_id, sample_size, win_rate, target_wr, evidence,
		       candidate_config, created_workspace_id, created_at,
		       instrument, timeframe, config_hash, outcome
		FROM rsi_cycles ORDER BY id DESC LIMIT 500`)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0, 50)
	for rows.Next() {
		var id, liveID int64
		var sample int
		var winRate, target float64
		var evidence, config []byte
		var createdID *int64
		var createdAt time.Time
		var instrument, timeframe, configHash, outcome string
		if err := rows.Scan(&id, &liveID, &sample, &winRate, &target, &evidence,
			&config, &createdID, &createdAt, &instrument, &timeframe, &configHash, &outcome); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, map[string]any{
			"id": id, "live_workspace_id": liveID, "sample_size": sample,
			"win_rate": winRate, "target_wr": target,
			"evidence": json.RawMessage(evidence), "candidate_config": json.RawMessage(config),
			"created_workspace_id": createdID,
			"created_at":           createdAt.UTC().Format(time.RFC3339),
			"instrument":           instrument, "timeframe": timeframe,
			"config_hash": configHash, "outcome": outcome,
		})
	}
	writeJSON(w, http.StatusOK, map[string]any{"cycles": out})
}

func (s *Server) recordRsiCycle(w http.ResponseWriter, r *http.Request) {
	var body struct {
		LiveWorkspaceID    int64           `json:"live_workspace_id"`
		SampleSize         int             `json:"sample_size"`
		WinRate            float64         `json:"win_rate"`
		TargetWR           float64         `json:"target_wr"`
		Evidence           json.RawMessage `json:"evidence"`
		CandidateConfig    json.RawMessage `json:"candidate_config"`
		CreatedWorkspaceID *int64          `json:"created_workspace_id"`
		Instrument         string          `json:"instrument"`
		Timeframe          string          `json:"timeframe"`
		ConfigHash         string          `json:"config_hash"`
		Outcome            string          `json:"outcome"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.LiveWorkspaceID == 0 || len(body.CandidateConfig) == 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: live_workspace_id and candidate_config are required"))
		return
	}
	if len(body.Evidence) == 0 {
		body.Evidence = json.RawMessage(`{}`)
	}
	var id int64
	if err := s.pool.QueryRow(r.Context(), `
		INSERT INTO rsi_cycles (live_workspace_id, sample_size, win_rate, target_wr,
		                        evidence, candidate_config, created_workspace_id,
		                        instrument, timeframe, config_hash, outcome)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) RETURNING id`,
		body.LiveWorkspaceID, body.SampleSize, body.WinRate, body.TargetWR,
		body.Evidence, body.CandidateConfig, body.CreatedWorkspaceID,
		body.Instrument, body.Timeframe, body.ConfigHash, body.Outcome).Scan(&id); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": id})
}

func (s *Server) closeAllPositions(w http.ResponseWriter, r *http.Request) {
	closed, errs := s.flattenAllPositions(r.Context(), "manual")
	status := http.StatusOK
	if len(errs) > 0 {
		status = http.StatusBadGateway
	}
	writeJSON(w, status, map[string]any{"closed": closed, "errors": errs})
}

func (s *Server) createWorkspace(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Name          string                  `json:"name"`
		CreatedBy     string                  `json:"created_by"`
		Config        gateway.WorkspaceConfig `json:"config"`
		AutoGenerated bool                    `json:"auto_generated"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	instrument, brokerSymbol, err := canonical.CanonicalInstrument(r.Context(), s.pool, body.Config.Instrument)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	body.Config.Instrument = instrument
	body.Config.BrokerSymbol = brokerSymbol
	id, err := s.gw.CreateWorkspace(r.Context(), body.Name, body.Config, body.CreatedBy)
	if err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	if body.AutoGenerated {
		if _, err := s.pool.Exec(r.Context(), `UPDATE workspaces SET auto_generated = true WHERE id = $1`, id); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	writeJSON(w, http.StatusCreated, map[string]any{"id": id, "status": "draft", "auto_generated": body.AutoGenerated})
}

func (s *Server) activate(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: invalid workspace id"))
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
	if err := s.gw.Activate(r.Context(), id); err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": id, "status": "live"})
}

func (s *Server) intent(w http.ResponseWriter, r *http.Request) {
	var req gateway.IntentRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if strings.TrimSpace(req.Symbol) == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: symbol is required"))
		return
	}
	resolvedSymbol, err := s.resolveSymbol(r.Context(), req.Symbol)
	if err != nil {
		writeErr(w, brokerRequestStatus(err), err)
		return
	}
	req.Symbol = resolvedSymbol
	if s.market != nil {
		info, err := s.market.Symbol(r.Context(), req.Symbol)
		if err != nil {
			writeErr(w, brokerRequestStatus(err), err)
			return
		}
		if req.SL <= 0 {
			writeErr(w, http.StatusBadRequest, errors.New("api: a stop loss is required; volume is derived from risk"))
			return
		}
		var equity float64
		if err := s.pool.QueryRow(r.Context(), "SELECT equity FROM accounts WHERE id = 1").Scan(&equity); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		tick, err := s.market.Price(r.Context(), req.Symbol)
		if err != nil {
			writeErr(w, brokerRequestStatus(err), err)
			return
		}
		if err := checkQuote(tick, time.Now().UTC(), defaultQuoteMaxAge); err != nil {
			writeErr(w, http.StatusUnprocessableEntity, err)
			return
		}
		entry := tick.Ask
		if req.Side == "sell" {
			entry = tick.Bid
		}
		if req.Side == "buy" {
			if req.SL >= entry {
				writeErr(w, http.StatusBadRequest, errors.New("api: buy stop loss must be below entry"))
				return
			}
			if req.TP > 0 && req.TP <= entry {
				writeErr(w, http.StatusBadRequest, errors.New("api: buy take profit must be above entry"))
				return
			}
		} else if req.Side == "sell" {
			if req.SL <= entry {
				writeErr(w, http.StatusBadRequest, errors.New("api: sell stop loss must be above entry"))
				return
			}
			if req.TP > 0 && req.TP >= entry {
				writeErr(w, http.StatusBadRequest, errors.New("api: sell take profit must be below entry"))
				return
			}
		}
		volume, err := sizing.Volume(equity, req.RiskPct, entry, req.SL,
			info.TickSize, info.TickValue, info.VolumeStep, info.VolumeMin, info.VolumeMax)
		if err != nil {
			writeErr(w, http.StatusBadRequest, err)
			return
		}
		req.ContractSize = info.ContractSize
		req.TickSize = info.TickSize
		req.TickValue = info.TickValue
		req.Volume = volume
		req.EffectiveRiskPct = sizing.ActualRiskPct(equity, volume, entry, req.SL, info.TickSize, info.TickValue)
		acc, err := s.market.Account(r.Context())
		if err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		if acc.Leverage <= 0 && info.MarginPerLot <= 0 {
			writeErr(w, http.StatusUnprocessableEntity, errors.New("api: broker leverage missing"))
			return
		}
		req.RequiredMargin = sizing.EffectiveRequiredMargin(info.MarginPerLot, entry, info.ContractSize, volume, float64(acc.Leverage))
		req.MarginFree = acc.MarginFree
	}
	res, err := s.gw.PlaceIntent(r.Context(), req)
	if err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	writeJSON(w, intentHTTPStatus(res.State), res)
}
