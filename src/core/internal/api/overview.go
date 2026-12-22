package api

import (
	"net/http"
	"time"
)

func (s *Server) equityCurve(w http.ResponseWriter, r *http.Request) {
	var workspaceID int64
	var instrument, symbol, timeframe string
	var equity float64
	if err := s.pool.QueryRow(r.Context(), `
		SELECT w.id, c.instrument, c.broker_symbol, c.timeframe, a.equity
		FROM workspaces w
		JOIN workspace_configs c ON c.workspace_id = w.id
		JOIN accounts a ON a.id = 1
		WHERE w.status = 'live'`).Scan(&workspaceID, &instrument, &symbol, &timeframe, &equity); err != nil {
		writeJSON(w, http.StatusOK, map[string]any{
			"workspace_id": 0,
			"symbol":       "",
			"timeframe":    "",
			"points":       []map[string]any{},
		})
		return
	}
	symbol = s.effectiveWorkspaceSymbol(r.Context(), instrument, symbol)
	rows, err := s.pool.Query(r.Context(), `
		SELECT closed_at, pnl, r_multiple
		FROM trades WHERE workspace_id = $1
		ORDER BY closed_at ASC, id ASC LIMIT 1000`, workspaceID)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()

	type point struct {
		ts     time.Time
		pnl    float64
		r      float64
		closed bool
	}
	var list []point
	var totalPnl, totalR float64
	for rows.Next() {
		var closed time.Time
		var pnl, r float64
		if err := rows.Scan(&closed, &pnl, &r); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		list = append(list, point{ts: closed, pnl: pnl, r: r, closed: true})
		totalPnl += pnl
		totalR += r
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	points := make([]map[string]any, 0, len(list)+1)
	if len(list) == 0 {
		points = append(points, map[string]any{
			"ts": time.Now().UTC().Unix(), "equity": equity,
			"pnl_cum": 0.0, "r_cum": 0.0, "n": 0,
		})
	} else {
		start := equity - totalPnl
		cumPnl, cumR := 0.0, 0.0
		points = append(points, map[string]any{
			"ts": list[0].ts.Add(-time.Second).UTC().Unix(), "equity": start,
			"pnl_cum": 0.0, "r_cum": 0.0, "n": 0,
		})
		for i, item := range list {
			cumPnl += item.pnl
			cumR += item.r
			points = append(points, map[string]any{
				"ts": item.ts.UTC().Unix(), "equity": start + cumPnl,
				"pnl_cum": cumPnl, "r_cum": cumR, "n": i + 1,
			})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"workspace_id":   workspaceID,
		"symbol":         symbol,
		"timeframe":      timeframe,
		"current_equity": equity,
		"total_pnl":      totalPnl,
		"total_r":        totalR,
		"trades":         len(list),
		"points":         points,
	})
}
