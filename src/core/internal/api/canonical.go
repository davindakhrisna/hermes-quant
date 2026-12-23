package api

import (
	"context"
	"errors"
	"net/http"
	"strings"

	"hermes-quant/core/internal/canonical"
)

func (s *Server) resolveSymbol(ctx context.Context, name string) (string, error) {
	return canonical.ResolveSymbol(ctx, s.pool, s.market, name)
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
	return s.effectiveWorkspaceSymbolQ(ctx, s.pool, instrument, stored)
}

func (s *Server) effectiveWorkspaceSymbolQ(ctx context.Context, q canonical.Querier, instrument, stored string) string {
	symbol, ok := canonical.ResolveWorkspaceSymbol(ctx, q, s.market, instrument, stored)
	if ok && symbol != "" {
		return symbol
	}
	return stored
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
