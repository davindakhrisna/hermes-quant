package api

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"strconv"
	"strings"

	"hermes-quant/core/internal/mt5instances"
)

func (s *Server) listMT5Instances(w http.ResponseWriter, r *http.Request) {
	svc := s.mt5Service()
	instances, err := svc.List(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"instances":     instances,
		"max_instances": svc.MaxInstances(),
		"portal_url":    strings.TrimRight(strings.TrimSpace(os.Getenv("MT5_PORTAL_PUBLIC_URL")), "/"),
	})
}

func (s *Server) createMT5Instance(w http.ResponseWriter, r *http.Request) {
	var req mt5instances.CreateRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	inst, err := s.mt5Service().Create(r.Context(), req)
	if err != nil {
		writeErr(w, mt5ErrorStatus(err), err)
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{
		"instance":         inst,
		"restart_required": false,
	})
}

func (s *Server) updateMT5Instance(w http.ResponseWriter, r *http.Request) {
	slug := r.PathValue("slug")
	var req mt5instances.UpdateRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	inst, err := s.mt5Service().Update(r.Context(), slug, req)
	if err != nil {
		writeErr(w, mt5ErrorStatus(err), err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"instance": inst})
}

func (s *Server) deleteMT5Instance(w http.ResponseWriter, r *http.Request) {
	slug := r.PathValue("slug")
	force := r.URL.Query().Get("force") == "true" || r.URL.Query().Get("force") == "1"
	if err := s.mt5Service().Delete(r.Context(), slug, force); err != nil {
		writeErr(w, mt5ErrorStatus(err), err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"deleted": slug,
	})
}

func (s *Server) restartMT5Instance(w http.ResponseWriter, r *http.Request) {
	slug := r.PathValue("slug")
	st, err := s.mt5Service().Restart(r.Context(), slug)
	if err != nil {
		writeErr(w, mt5ErrorStatus(err), err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"restarted": slug,
		"container": st,
	})
}

func (s *Server) listMT5Executions(w http.ResponseWriter, r *http.Request) {
	limit := 50
	if raw := r.URL.Query().Get("limit"); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 && n <= 200 {
			limit = n
		}
	}
	rows, err := s.mt5Service().ListExecutions(r.Context(), limit)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"executions": rows})
}

type mt5HealthCheckRequest struct {
	Mode   string `json:"mode"`
	Symbol string `json:"symbol"`
}

func (s *Server) healthCheckMT5Instance(w http.ResponseWriter, r *http.Request) {
	slug := r.PathValue("slug")
	var req mt5HealthCheckRequest
	if r.Body != nil {
		err := json.NewDecoder(r.Body).Decode(&req)
		if err != nil && !errors.Is(err, io.EOF) {
			writeErr(w, http.StatusBadRequest, err)
			return
		}
	}
	result, err := s.mt5Service().HealthCheck(r.Context(), slug, req.Mode, req.Symbol)
	if err != nil {
		writeErr(w, mt5ErrorStatus(err), err)
		return
	}
	writeJSON(w, http.StatusOK, result)
}

func (s *Server) mt5Service() *mt5instances.Service {
	if s.mt5Instances != nil {
		return s.mt5Instances
	}
	return mt5instances.NewService(s.pool, s.market, nil, mt5instances.DefaultMaxInstances)
}

func mt5ErrorStatus(err error) int {
	switch {
	case errors.Is(err, mt5instances.ErrCannotDeletePrimary):
		return http.StatusForbidden
	case errors.Is(err, mt5instances.ErrNotFound):
		return http.StatusNotFound
	case errors.Is(err, mt5instances.ErrAlreadyExists),
		errors.Is(err, mt5instances.ErrOpenPositions),
		errors.Is(err, mt5instances.ErrInstanceLimitReached):
		return http.StatusConflict
	case errors.Is(err, mt5instances.ErrInvalidSlug):
		return http.StatusBadRequest
	case errors.Is(err, mt5instances.ErrManagerUnavailable):
		return http.StatusServiceUnavailable
	default:
		if strings.Contains(err.Error(), "must be") || strings.Contains(err.Error(), "invalid ") || strings.Contains(err.Error(), "out of range") || strings.Contains(err.Error(), "cannot be disabled") {
			return http.StatusBadRequest
		}
		return http.StatusServiceUnavailable
	}
}
