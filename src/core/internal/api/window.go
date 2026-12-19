package api

import (
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
)

func (s *Server) updateTradeWindow(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: invalid workspace id"))
		return
	}
	var body struct {
		SessionStartUTC string `json:"session_start_utc"`
		SessionEndUTC   string `json:"session_end_utc"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	cfg, err := s.gw.UpdateTradeWindow(r.Context(), id, body.SessionStartUTC, body.SessionEndUTC)
	if err != nil {
		writeErr(w, statusFor(err), err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"id":                id,
		"session_start_utc": cfg.SessionStartUTC,
		"session_end_utc":   cfg.SessionEndUTC,
	})
}
