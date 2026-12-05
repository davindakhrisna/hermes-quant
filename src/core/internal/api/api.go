package api

import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"strconv"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/account"
	"hermes-quant/core/internal/gate"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/recon"
)

type Server struct {
	gw     *gateway.Gateway
	pool   *pgxpool.Pool
	market *market.Client
	syncFn func(context.Context) error
}

func New(gw *gateway.Gateway, pool *pgxpool.Pool, marketClient *market.Client, syncFn func(context.Context) error) http.Handler {
	s := &Server{gw: gw, pool: pool, market: marketClient, syncFn: syncFn}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", s.health)
	mux.HandleFunc("GET /api/state", s.state)
	mux.HandleFunc("GET /api/pnl", s.pnl)
	mux.HandleFunc("GET /api/bars", s.bars)
	mux.HandleFunc("GET /api/trades", s.trades)
	mux.HandleFunc("GET /api/gate", s.gateVerdict)
	mux.HandleFunc("GET /api/postmortems", s.postmortems)
	mux.HandleFunc("POST /api/postmortems", s.recordPostmortem)
	mux.HandleFunc("GET /api/settings", s.settings)
	mux.HandleFunc("POST /api/settings/live", s.setLive)
	mux.HandleFunc("GET /api/workspace", s.workspace)
	mux.HandleFunc("GET /api/symbol", s.symbol)
	mux.HandleFunc("GET /api/price", s.price)
	mux.HandleFunc("GET /api/deals", s.deals)
	mux.HandleFunc("GET /api/reconciliation", s.reconciliation)
	mux.HandleFunc("POST /api/workspaces", s.createWorkspace)
	mux.HandleFunc("POST /api/workspaces/{id}/activate", s.activate)
	mux.HandleFunc("POST /api/intents", s.intent)
	mux.HandleFunc("POST /api/positions/{ticket}/close", s.closePosition)
	mux.HandleFunc("POST /api/halt", s.halt)
	mux.HandleFunc("POST /api/resume", s.resume)
	mux.HandleFunc("POST /api/accounts/sync", s.syncNow)
	return mux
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

func statusFor(err error) int {
	switch {
	case errors.Is(err, gateway.ErrNotFound):
		return http.StatusNotFound
	case errors.Is(err, gateway.ErrNoLiveWorkspace),
		errors.Is(err, gateway.ErrWorkspaceNotLive),
		errors.Is(err, gateway.ErrNotFlat),
		errors.Is(err, gateway.ErrIntentConflict),
		errors.Is(err, gateway.ErrDuplicateConfig),
		errors.Is(err, gateway.ErrWorkspaceStatus):
		return http.StatusConflict
	default:
		return http.StatusBadRequest
	}
}

func (s *Server) health(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok", "service": "core"})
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
		if err != nil || parsed <= 0 || parsed > 5000 {
			writeErr(w, http.StatusBadRequest, errors.New("api: limit must be 1..5000"))
			return
		}
		limit = parsed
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
	query := "SELECT ticket, symbol, side, volume, open_price, close_price, pnl, r_multiple, exit_reason, closed_at FROM trades ORDER BY closed_at DESC LIMIT $1"
	rows, err := s.pool.Query(r.Context(), query, limit)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()

	out := make([]map[string]any, 0, limit)
	for rows.Next() {
		var ticket, symbol, side, reason string
		var volume, openPrice, closePrice, pnl, r float64
		var closed time.Time
		if err := rows.Scan(&ticket, &symbol, &side, &volume, &openPrice, &closePrice, &pnl, &r, &reason, &closed); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, map[string]any{
			"ticket": ticket, "symbol": symbol, "side": side, "volume": volume,
			"open_price": openPrice, "close_price": closePrice,
			"pnl": pnl, "r_multiple": r, "exit_reason": reason,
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
		if err := account.CloseAll(r.Context(), s.market); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "halted", "reason": body.Reason})
}

func (s *Server) resume(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Source string `json:"source"`
	}
	if r.Body != nil {
		_ = json.NewDecoder(r.Body).Decode(&body)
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
	var allowLive bool
	var dailyDD, maxRisk float64
	var maxPositions int
	if err := s.pool.QueryRow(r.Context(), "SELECT allow_live, daily_dd_pct, max_risk_pct, max_positions FROM account_guardrails WHERE account_id = 1").
		Scan(&allowLive, &dailyDD, &maxRisk, &maxPositions); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"allow_live": allowLive, "daily_dd_pct": dailyDD,
		"max_risk_pct": maxRisk, "max_positions": maxPositions,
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
	var symbol, timeframe, start, end string
	var targetWR, targetRR float64
	err := s.pool.QueryRow(r.Context(), "SELECT c.broker_symbol, c.timeframe, c.session_start_utc, c.session_end_utc, c.target_wr, c.target_rr FROM workspace_configs c JOIN workspaces w ON w.id = c.workspace_id WHERE w.status = 'live'").
		Scan(&symbol, &timeframe, &start, &end, &targetWR, &targetRR)
	if err != nil {
		writeErr(w, http.StatusNotFound, errors.New("api: no live workspace"))
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"symbol": symbol, "timeframe": timeframe, "session_start_utc": start,
		"session_end_utc": end, "target_wr": targetWR, "target_rr": targetRR,
	})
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
	tick, err := s.market.Price(r.Context(), name)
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
	info, err := s.market.Symbol(r.Context(), name)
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
	rows, err := s.pool.Query(r.Context(), "SELECT ticket FROM fills ORDER BY created_at DESC LIMIT 1000")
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
	price, err := s.market.Close(r.Context(), id)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	result, err := s.gw.RecordClose(r.Context(), ticket, price, "manual")
	if err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	writeJSON(w, http.StatusOK, result)
}

func (s *Server) gateVerdict(w http.ResponseWriter, r *http.Request) {
	rows, err := s.pool.Query(r.Context(), `
		SELECT t.r_multiple FROM trades t
		JOIN workspaces w ON w.id = t.workspace_id
		WHERE w.status = 'live'
		ORDER BY t.closed_at`)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	rs := make([]float64, 0, 256)
	for rows.Next() {
		var rMultiple float64
		if err := rows.Scan(&rMultiple); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		rs = append(rs, rMultiple)
	}
	writeJSON(w, http.StatusOK, gate.Evaluate(rs))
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
	rows, err := s.pool.Query(r.Context(), `SELECT ticket, category, pnl_r, rewrite_allowed, evidence, created_at
		FROM postmortems ORDER BY created_at DESC LIMIT 200`)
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
		if err := rows.Scan(&ticket, &category, &pnlR, &rewrite, &evidence, &created); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, map[string]any{
			"ticket": ticket, "category": category, "pnl_r": pnlR,
			"rewrite_allowed": rewrite, "evidence": json.RawMessage(evidence),
			"created_at": created.UTC().Format(time.RFC3339),
		})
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

func (s *Server) createWorkspace(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Name      string                  `json:"name"`
		CreatedBy string                  `json:"created_by"`
		Config    gateway.WorkspaceConfig `json:"config"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	id, err := s.gw.CreateWorkspace(r.Context(), body.Name, body.Config, body.CreatedBy)
	if err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{"id": id, "status": "draft"})
}

func (s *Server) activate(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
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
	if s.market != nil {
		info, err := s.market.Symbol(r.Context(), req.Symbol)
		if err != nil {
			writeErr(w, http.StatusBadRequest, err)
			return
		}
		req.ContractSize = info.ContractSize
		req.TickSize = info.TickSize
		req.TickValue = info.TickValue
		if req.Volume < info.VolumeMin {
			writeErr(w, http.StatusBadRequest, errors.New("api: volume below the symbol minimum"))
			return
		}
	}
	res, err := s.gw.PlaceIntent(r.Context(), req)
	if err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	status := http.StatusOK
	if res.State == "rejected" {
		status = http.StatusUnprocessableEntity
	}
	writeJSON(w, status, res)
}
