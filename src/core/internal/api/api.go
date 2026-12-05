package api

import (
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"strconv"

	"hermes-quant/core/internal/gateway"
)

type Server struct {
	gw *gateway.Gateway
}

func New(gw *gateway.Gateway) http.Handler {
	s := &Server{gw: gw}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", s.health)
	mux.HandleFunc("GET /api/state", s.state)
	mux.HandleFunc("GET /api/pnl", s.pnl)
	mux.HandleFunc("POST /api/workspaces", s.createWorkspace)
	mux.HandleFunc("POST /api/workspaces/{id}/activate", s.activate)
	mux.HandleFunc("POST /api/intents", s.intent)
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
	case errors.Is(err, gateway.ErrNoLiveWorkspace), errors.Is(err, gateway.ErrWorkspaceNotLive):
		return http.StatusConflict
	case errors.Is(err, gateway.ErrNotFlat), errors.Is(err, gateway.ErrIntentConflict),
		errors.Is(err, gateway.ErrDuplicateConfig), errors.Is(err, gateway.ErrWorkspaceStatus):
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
	v, err := s.gw.Pnl(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, v)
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
