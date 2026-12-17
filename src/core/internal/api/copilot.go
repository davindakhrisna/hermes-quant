package api

import (
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"time"

	"github.com/jackc/pgx/v5"
)

func (s *Server) listCopilotSignals(w http.ResponseWriter, r *http.Request) {
	limit := 30
	if raw := r.URL.Query().Get("limit"); raw != "" {
		if parsed, err := strconv.Atoi(raw); err == nil && parsed > 0 && parsed <= 200 {
			limit = parsed
		}
	}
	rows, err := s.pool.Query(r.Context(), `
		SELECT id, workspace_id, bar_ts, symbol, timeframe, side, entry_price,
		       sl, tp, volume, risk_pct, macro_note, rationale, status, created_at, decided_at
		FROM copilot_signals
		ORDER BY created_at DESC LIMIT $1`, limit)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()

	out := make([]map[string]any, 0, limit)
	for rows.Next() {
		var id, wsID, barTS int64
		var symbol, tf, side, macroNote, rationale, status string
		var entry, sl, tp, volume, riskPct float64
		var created time.Time
		var decided *time.Time
		if err := rows.Scan(&id, &wsID, &barTS, &symbol, &tf, &side, &entry,
			&sl, &tp, &volume, &riskPct, &macroNote, &rationale, &status, &created, &decided); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		row := map[string]any{
			"id": id, "workspace_id": wsID, "bar_ts": barTS,
			"symbol": symbol, "timeframe": tf, "side": side,
			"entry_price": entry, "sl": sl, "tp": tp,
			"volume": volume, "risk_pct": riskPct,
			"macro_note": macroNote, "rationale": rationale,
			"status": status, "created_at": created.UTC().Format(time.RFC3339),
		}
		if decided != nil {
			row["decided_at"] = decided.UTC().Format(time.RFC3339)
		}
		out = append(out, row)
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"signals": out})
}

func (s *Server) createCopilotSignal(w http.ResponseWriter, r *http.Request) {
	var body struct {
		WorkspaceID int64   `json:"workspace_id"`
		BarTS       int64   `json:"bar_ts"`
		Symbol      string  `json:"symbol"`
		Timeframe   string  `json:"timeframe"`
		Side        string  `json:"side"`
		EntryPrice  float64 `json:"entry_price"`
		SL          float64 `json:"sl"`
		TP          float64 `json:"tp"`
		Volume      float64 `json:"volume"`
		RiskPct     float64 `json:"risk_pct"`
		MacroNote   string  `json:"macro_note"`
		Rationale   string  `json:"rationale"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.WorkspaceID <= 0 || body.BarTS <= 0 || body.Symbol == "" || (body.Side != "buy" && body.Side != "sell") {
		writeErr(w, http.StatusBadRequest, errors.New("api: workspace_id, bar_ts, symbol and side (buy|sell) are required"))
		return
	}
	if body.EntryPrice <= 0 || body.SL <= 0 || body.Volume <= 0 || body.RiskPct <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: entry_price, sl, volume and risk_pct must be positive"))
		return
	}
	var id int64
	err := s.pool.QueryRow(r.Context(), `
		INSERT INTO copilot_signals (
			workspace_id, bar_ts, symbol, timeframe, side, entry_price,
			sl, tp, volume, risk_pct, macro_note, rationale
		) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
		ON CONFLICT (workspace_id, bar_ts, side) DO NOTHING
		RETURNING id`,
		body.WorkspaceID, body.BarTS, body.Symbol, body.Timeframe, body.Side,
		body.EntryPrice, body.SL, body.TP, body.Volume, body.RiskPct,
		body.MacroNote, body.Rationale).Scan(&id)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeJSON(w, http.StatusOK, map[string]any{"status": "exists"})
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{"id": id, "status": "pending"})
}

func (s *Server) decideCopilotSignal(newStatus string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
		if err != nil {
			writeErr(w, http.StatusBadRequest, err)
			return
		}
		tag, err := s.pool.Exec(r.Context(),
			"UPDATE copilot_signals SET status = $1, decided_at = now() WHERE id = $2", newStatus, id)
		if err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		if tag.RowsAffected() == 0 {
			writeErr(w, http.StatusNotFound, errors.New("api: copilot signal not found"))
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"id": id, "status": newStatus})
	}
}
