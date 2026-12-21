package api

import (
	"context"
	"errors"
	"net/http"

	"hermes-quant/core/internal/canonical"
)

func (s *Server) resolveSymbol(ctx context.Context, name string) (string, error) {
	if name == "" {
		return "", errors.New("api: symbol is required")
	}
	if _, ok := canonical.CanonicalOf(name); !ok {
		return name, nil
	}
	return canonical.BrokerSymbol(ctx, s.pool, name)
}

func (s *Server) canonicalSymbols(w http.ResponseWriter, r *http.Request) {
	items, err := canonical.List(r.Context(), s.pool)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"symbols": items})
}

func (s *Server) refreshCanonicalSymbols(w http.ResponseWriter, r *http.Request) {
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: no broker connected"))
		return
	}
	if err := canonical.Refresh(r.Context(), s.pool, s.market); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	items, err := canonical.List(r.Context(), s.pool)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"symbols": items})
}
