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

func (s *Server) writeCanonicalSymbols(
	w http.ResponseWriter,
	r *http.Request,
	unresolved []string,
) {
	items, err := canonical.List(r.Context(), s.pool)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	body := map[string]any{"symbols": items}
	if len(unresolved) > 0 {
		body["unresolved"] = unresolved
	}
	writeJSON(w, http.StatusOK, body)
}

func (s *Server) canonicalSymbols(w http.ResponseWriter, r *http.Request) {
	s.writeCanonicalSymbols(w, r, nil)
}

func (s *Server) refreshCanonicalSymbols(w http.ResponseWriter, r *http.Request) {
	if s.market == nil {
		writeErr(w, http.StatusServiceUnavailable, errors.New("api: no broker connected"))
		return
	}
	err := canonical.Refresh(r.Context(), s.pool, s.market)
	if err != nil {
		var unresolved *canonical.UnresolvedError
		if !errors.As(err, &unresolved) {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		s.writeCanonicalSymbols(w, r, unresolved.Failures)
		return
	}
	s.writeCanonicalSymbols(w, r, nil)
}
