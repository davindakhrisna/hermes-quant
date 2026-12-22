package api

import (
	"context"
	"errors"
	"net/http"
	"strings"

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

func chooseWorkspaceSymbol(canonicalSymbol, stored string, storedSelectable bool) string {
	stored = strings.TrimSpace(stored)
	canonicalSymbol = strings.TrimSpace(canonicalSymbol)
	if stored == "" || canonicalSymbol == "" || canonicalSymbol == stored {
		return stored
	}
	if storedSelectable {
		return stored
	}
	return canonicalSymbol
}

func (s *Server) effectiveWorkspaceSymbol(ctx context.Context, instrument, stored string) string {
	resolved, err := canonical.BrokerSymbol(ctx, s.pool, instrument)
	if err != nil {
		return stored
	}
	if strings.TrimSpace(resolved) == strings.TrimSpace(stored) {
		return stored
	}
	selectable := false
	if s.market != nil {
		info, err := s.market.Symbol(ctx, stored)
		if err == nil && strings.EqualFold(strings.TrimSpace(info.Name), strings.TrimSpace(stored)) {
			selectable = true
		}
	}
	return chooseWorkspaceSymbol(resolved, stored, selectable)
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
