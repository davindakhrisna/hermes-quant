package api

import (
	"context"
	"errors"
	"log"
	"net/http"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/canonical"
	"hermes-quant/core/internal/history"
	"hermes-quant/core/internal/market"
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

func backfillCanonicalAsync(pool *pgxpool.Pool, client *market.Client) {
	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Minute)
	defer cancel()
	if err := history.BackfillResolved(ctx, pool, client); err != nil {
		log.Printf("api: canonical history backfill: %v", err)
	}
}

func (s *Server) triggerCanonicalBackfill() {
	if s.market == nil || s.pool == nil {
		return
	}
	go backfillCanonicalAsync(s.pool, s.market)
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (w *statusRecorder) WriteHeader(code int) {
	w.status = code
	w.ResponseWriter.WriteHeader(code)
}

func (w *statusRecorder) Write(b []byte) (int, error) {
	if w.status == 0 {
		w.status = http.StatusOK
	}
	return w.ResponseWriter.Write(b)
}

func WithCanonicalBackfill(next http.Handler, pool *pgxpool.Pool, client *market.Client) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if client == nil || pool == nil || r.Method != http.MethodPost ||
			!strings.HasPrefix(r.URL.Path, "/api/canonical-symbols/") ||
			r.URL.Path == "/api/canonical-symbols/refresh" {
			next.ServeHTTP(w, r)
			return
		}
		rec := &statusRecorder{ResponseWriter: w, status: http.StatusOK}
		next.ServeHTTP(rec, r)
		if rec.status == http.StatusOK {
			go backfillCanonicalAsync(pool, client)
		}
	})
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
		s.triggerCanonicalBackfill()
		s.writeCanonicalSymbols(w, r, unresolved.Failures)
		return
	}
	s.triggerCanonicalBackfill()
	s.writeCanonicalSymbols(w, r, nil)
}
