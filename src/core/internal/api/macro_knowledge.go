package api

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

type MacroBiasInput struct {
	Instrument      string          `json:"instrument"`
	DirectionalBias float64         `json:"directional_bias"`
	Regime          string          `json:"regime"`
	VSIRegime       string          `json:"vsi_regime"`
	Confidence      float64         `json:"confidence"`
	FOMCImplied     json.RawMessage `json:"fomc_implied"`
	Derivatives     json.RawMessage `json:"derivatives"`
	EvidenceCardIDs []string        `json:"evidence_card_ids"`
	Rationale       string          `json:"rationale"`
	ComputedAt      string          `json:"computed_at"`
	ValidUntil      string          `json:"valid_until"`
}

func validateMacroBiasInput(in MacroBiasInput) (time.Time, time.Time, error) {
	switch in.Instrument {
	case "BTCUSD", "USTEC", "XAUUSD":
	default:
		return time.Time{}, time.Time{}, fmt.Errorf("api: unsupported instrument %q", in.Instrument)
	}
	if in.DirectionalBias < -1 || in.DirectionalBias > 1 {
		return time.Time{}, time.Time{}, errors.New("api: directional_bias must be in [-1, 1]")
	}
	if in.Confidence < 0 || in.Confidence > 1 {
		return time.Time{}, time.Time{}, errors.New("api: confidence must be in [0, 1]")
	}
	if strings.TrimSpace(in.Regime) == "" {
		return time.Time{}, time.Time{}, errors.New("api: regime is required")
	}
	computedAt := time.Now().UTC()
	if in.ComputedAt != "" {
		parsed, err := time.Parse(time.RFC3339, in.ComputedAt)
		if err != nil {
			return time.Time{}, time.Time{}, fmt.Errorf("api: invalid computed_at: %w", err)
		}
		computedAt = parsed.UTC()
	}
	if in.ValidUntil == "" {
		return time.Time{}, time.Time{}, errors.New("api: valid_until is required")
	}
	validUntil, err := time.Parse(time.RFC3339, in.ValidUntil)
	if err != nil {
		return time.Time{}, time.Time{}, fmt.Errorf("api: invalid valid_until: %w", err)
	}
	validUntil = validUntil.UTC()
	if !validUntil.After(computedAt) {
		return time.Time{}, time.Time{}, errors.New("api: valid_until must be after computed_at")
	}
	return computedAt, validUntil, nil
}

func (s *Server) getMacroBias(w http.ResponseWriter, r *http.Request) {
	instrument := strings.ToUpper(strings.TrimSpace(r.URL.Query().Get("instrument")))
	if instrument == "" {
		instrument = "BTCUSD"
	}
	switch instrument {
	case "BTCUSD", "USTEC", "XAUUSD":
	default:
		writeErr(w, http.StatusBadRequest, fmt.Errorf("api: unsupported instrument %q", instrument))
		return
	}

	var id int64
	var bias, confidence float64
	var regime, vsiRegime, rationale string
	var fomcRaw, derivRaw []byte
	var cardIDs []string
	var computedAt, validUntil time.Time
	err := s.pool.QueryRow(r.Context(), `
		SELECT id, directional_bias, regime, vsi_regime, confidence,
		       fomc_implied, derivatives, evidence_card_ids, rationale,
		       computed_at, valid_until
		FROM macro_bias_snapshots
		WHERE instrument = $1
		ORDER BY computed_at DESC, id DESC LIMIT 1`, instrument).Scan(
		&id, &bias, &regime, &vsiRegime, &confidence,
		&fomcRaw, &derivRaw, &cardIDs, &rationale,
		&computedAt, &validUntil,
	)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeJSON(w, http.StatusOK, map[string]any{
				"instrument":       instrument,
				"directional_bias": 0.0,
				"regime":           "unknown",
				"vsi_regime":       "normal",
				"confidence":       0.0,
				"stale":            true,
			})
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	now := time.Now().UTC()
	stale := now.After(validUntil)
	if cardIDs == nil {
		cardIDs = []string{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"id":                id,
		"instrument":        instrument,
		"directional_bias":  bias,
		"regime":            regime,
		"vsi_regime":        vsiRegime,
		"confidence":        confidence,
		"fomc_implied":      json.RawMessage(fomcRaw),
		"derivatives":       json.RawMessage(derivRaw),
		"evidence_card_ids": cardIDs,
		"rationale":         rationale,
		"computed_at":       computedAt.UTC().Format(time.RFC3339),
		"valid_until":       validUntil.UTC().Format(time.RFC3339),
		"stale":             stale,
	})
}

func (s *Server) recordMacroBias(w http.ResponseWriter, r *http.Request) {
	var in MacroBiasInput
	if err := json.NewDecoder(r.Body).Decode(&in); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	computedAt, validUntil, err := validateMacroBiasInput(in)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if in.VSIRegime == "" {
		in.VSIRegime = "normal"
	}
	if len(in.FOMCImplied) == 0 {
		in.FOMCImplied = json.RawMessage(`{}`)
	}
	if len(in.Derivatives) == 0 {
		in.Derivatives = json.RawMessage(`{}`)
	}
	if in.EvidenceCardIDs == nil {
		in.EvidenceCardIDs = []string{}
	}
	var id int64
	err = s.pool.QueryRow(r.Context(), `
		INSERT INTO macro_bias_snapshots (
			instrument, directional_bias, regime, vsi_regime, confidence,
			fomc_implied, derivatives, evidence_card_ids, rationale,
			computed_at, valid_until
		) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
		RETURNING id`,
		in.Instrument, in.DirectionalBias, in.Regime, in.VSIRegime, in.Confidence,
		in.FOMCImplied, in.Derivatives, in.EvidenceCardIDs, in.Rationale,
		computedAt, validUntil,
	).Scan(&id)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{"id": id, "instrument": in.Instrument})
}

func (s *Server) listMacroHistory(w http.ResponseWriter, r *http.Request) {
	instrument := strings.ToUpper(strings.TrimSpace(r.URL.Query().Get("instrument")))
	if instrument == "" {
		instrument = "BTCUSD"
	}
	limit := 500
	if raw := r.URL.Query().Get("limit"); raw != "" {
		if parsed, err := strconv.Atoi(raw); err == nil && parsed > 0 && parsed <= 2000 {
			limit = parsed
		}
	}
	rows, err := s.pool.Query(r.Context(), `
		SELECT directional_bias, regime, vsi_regime, confidence, computed_at, valid_until
		FROM (
			SELECT directional_bias, regime, vsi_regime, confidence, computed_at, valid_until
			FROM macro_bias_snapshots
			WHERE instrument = $1
			ORDER BY computed_at DESC LIMIT $2
		) sub
		ORDER BY computed_at ASC`, instrument, limit)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0, limit)
	for rows.Next() {
		var bias, conf float64
		var regime, vsi string
		var computedAt, validUntil time.Time
		if err := rows.Scan(&bias, &regime, &vsi, &conf, &computedAt, &validUntil); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, map[string]any{
			"instrument":       instrument,
			"directional_bias": bias,
			"regime":           regime,
			"vsi_regime":       vsi,
			"confidence":       conf,
			"computed_at":      computedAt.UTC().Format(time.RFC3339),
			"valid_until":      validUntil.UTC().Format(time.RFC3339),
		})
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"instrument": instrument, "snapshots": out})
}

type KnowledgeCardInput struct {
	CardID      string          `json:"card_id"`
	CardType    string          `json:"card_type"`
	Title       string          `json:"title"`
	Summary     string          `json:"summary"`
	Tickers     []string        `json:"tickers"`
	Tags        []string        `json:"tags"`
	SourceURL   string          `json:"source_url"`
	SourceGrade string          `json:"source_grade"`
	Verdict     string          `json:"verdict"`
	CoreClaims  json.RawMessage `json:"core_claims"`
	FactCheck   json.RawMessage `json:"fact_check"`
	Takeaways   json.RawMessage `json:"takeaways"`
	Boundaries  json.RawMessage `json:"boundaries"`
	RelatedIDs  []string        `json:"related_ids"`
	PublishedAt string          `json:"published_at"`
	ExpiresAt   string          `json:"expires_at"`
}

func validateKnowledgeCardInput(in KnowledgeCardInput) (*time.Time, *time.Time, error) {
	if strings.TrimSpace(in.CardID) == "" || len(in.CardID) > 128 {
		return nil, nil, errors.New("api: valid card_id is required")
	}
	switch in.CardType {
	case "macro_event", "market_regime", "trade_postmortem", "strategy_hypothesis", "falsification_lesson":
	default:
		return nil, nil, fmt.Errorf("api: invalid card_type %q", in.CardType)
	}
	if strings.TrimSpace(in.Title) == "" || strings.TrimSpace(in.Summary) == "" {
		return nil, nil, errors.New("api: title and summary are required")
	}
	switch in.SourceGrade {
	case "S", "A", "B", "C", "D", "E":
	default:
		return nil, nil, fmt.Errorf("api: invalid source_grade %q", in.SourceGrade)
	}
	switch in.Verdict {
	case "supported", "contradicted", "mixed", "insufficient":
	default:
		return nil, nil, fmt.Errorf("api: invalid verdict %q", in.Verdict)
	}
	// Evidence Contract enforcement in code: C/D/E source alone cannot yield 'supported'.
	if in.Verdict == "supported" && (in.SourceGrade == "C" || in.SourceGrade == "D" || in.SourceGrade == "E") {
		return nil, nil, errors.New("api: evidence contract forbids verdict=supported for C/D/E grade source")
	}
	var pubPtr, expPtr *time.Time
	if in.PublishedAt != "" {
		t, err := time.Parse(time.RFC3339, in.PublishedAt)
		if err != nil {
			return nil, nil, fmt.Errorf("api: invalid published_at: %w", err)
		}
		u := t.UTC()
		pubPtr = &u
	}
	if in.ExpiresAt != "" {
		t, err := time.Parse(time.RFC3339, in.ExpiresAt)
		if err != nil {
			return nil, nil, fmt.Errorf("api: invalid expires_at: %w", err)
		}
		u := t.UTC()
		expPtr = &u
	}
	return pubPtr, expPtr, nil
}

func (s *Server) upsertKnowledgeCard(w http.ResponseWriter, r *http.Request) {
	var in KnowledgeCardInput
	if err := json.NewDecoder(r.Body).Decode(&in); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	pubPtr, expPtr, err := validateKnowledgeCardInput(in)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if in.Tickers == nil {
		in.Tickers = []string{}
	}
	if in.Tags == nil {
		in.Tags = []string{}
	}
	if in.RelatedIDs == nil {
		in.RelatedIDs = []string{}
	}
	if len(in.CoreClaims) == 0 {
		in.CoreClaims = json.RawMessage(`[]`)
	}
	if len(in.FactCheck) == 0 {
		in.FactCheck = json.RawMessage(`{}`)
	}
	if len(in.Takeaways) == 0 {
		in.Takeaways = json.RawMessage(`[]`)
	}
	if len(in.Boundaries) == 0 {
		in.Boundaries = json.RawMessage(`[]`)
	}

	_, err = s.pool.Exec(r.Context(), `
		INSERT INTO knowledge_cards (
			card_id, card_type, title, summary, tickers, tags,
			source_url, source_grade, verdict, core_claims, fact_check,
			takeaways, boundaries, related_ids, published_at, expires_at,
			status, updated_at
		) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,'active',now())
		ON CONFLICT (card_id) DO UPDATE SET
			card_type = EXCLUDED.card_type,
			title = EXCLUDED.title,
			summary = EXCLUDED.summary,
			tickers = EXCLUDED.tickers,
			tags = EXCLUDED.tags,
			source_url = EXCLUDED.source_url,
			source_grade = EXCLUDED.source_grade,
			verdict = EXCLUDED.verdict,
			core_claims = EXCLUDED.core_claims,
			fact_check = EXCLUDED.fact_check,
			takeaways = EXCLUDED.takeaways,
			boundaries = EXCLUDED.boundaries,
			related_ids = EXCLUDED.related_ids,
			published_at = EXCLUDED.published_at,
			expires_at = EXCLUDED.expires_at,
			-- Never resurrect a retracted card via periodic re-upsert.
			status = CASE WHEN knowledge_cards.status = 'retracted' THEN 'retracted' ELSE 'active' END,
			retracted_reason = CASE WHEN knowledge_cards.status = 'retracted' THEN knowledge_cards.retracted_reason ELSE '' END,
			updated_at = now()`,
		in.CardID, in.CardType, in.Title, in.Summary, in.Tickers, in.Tags,
		in.SourceURL, in.SourceGrade, in.Verdict, in.CoreClaims, in.FactCheck,
		in.Takeaways, in.Boundaries, in.RelatedIDs, pubPtr, expPtr,
	)
	if err != nil {
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) && pgErr.Code == "23505" {
			writeErr(w, http.StatusConflict, errors.New("api: active knowledge card with same source_url already exists"))
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"card_id": in.CardID, "status": "active"})
}

func (s *Server) listKnowledgeCards(w http.ResponseWriter, r *http.Request) {
	limit := 50
	if raw := r.URL.Query().Get("limit"); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed <= 0 || parsed > 200 {
			writeErr(w, http.StatusBadRequest, errors.New("api: limit must be 1..200"))
			return
		}
		limit = parsed
	}
	status := r.URL.Query().Get("status")
	if status == "" {
		status = "active"
	}
	cardType := r.URL.Query().Get("card_type")
	ticker := strings.ToUpper(strings.TrimSpace(r.URL.Query().Get("ticker")))
	var pubAfter *time.Time
	if raw := r.URL.Query().Get("published_after"); raw != "" {
		t, err := time.Parse(time.RFC3339, raw)
		if err != nil {
			writeErr(w, http.StatusBadRequest, fmt.Errorf("api: invalid published_after: %w", err))
			return
		}
		u := t.UTC()
		pubAfter = &u
	}

	// Fail-closed freshness: when published_after is set, published_at IS NOT NULL is mandatory.
	rows, err := s.pool.Query(r.Context(), `
		SELECT card_id, card_type, title, summary, tickers, tags,
		       source_url, source_grade, verdict, core_claims, fact_check,
		       takeaways, boundaries, related_ids, published_at, expires_at,
		       status, retracted_reason, updated_at
		FROM knowledge_cards
		WHERE status = $1
		  AND ($2 = '' OR card_type = $2)
		  AND ($3 = '' OR $3 = ANY(tickers))
		  AND ($4::timestamptz IS NULL OR (published_at IS NOT NULL AND published_at >= $4))
		ORDER BY updated_at DESC LIMIT $5`,
		status, cardType, ticker, pubAfter, limit,
	)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()

	out := make([]map[string]any, 0, limit)
	for rows.Next() {
		card, err := scanKnowledgeCard(rows)
		if err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		out = append(out, card)
	}
	writeJSON(w, http.StatusOK, map[string]any{"cards": out})
}

func (s *Server) getKnowledgeCard(w http.ResponseWriter, r *http.Request) {
	cardID := r.PathValue("id")
	row := s.pool.QueryRow(r.Context(), `
		SELECT card_id, card_type, title, summary, tickers, tags,
		       source_url, source_grade, verdict, core_claims, fact_check,
		       takeaways, boundaries, related_ids, published_at, expires_at,
		       status, retracted_reason, updated_at
		FROM knowledge_cards WHERE card_id = $1`, cardID)
	card, err := scanKnowledgeCard(row)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			writeErr(w, http.StatusNotFound, errors.New("api: knowledge card not found"))
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, card)
}

func (s *Server) retractKnowledgeCard(w http.ResponseWriter, r *http.Request) {
	cardID := r.PathValue("id")
	var body struct {
		Reason string `json:"reason"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if strings.TrimSpace(body.Reason) == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: retraction reason is required"))
		return
	}
	tx, err := s.pool.Begin(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer func() { _ = tx.Rollback(r.Context()) }()

	tag, err := tx.Exec(r.Context(), `
		UPDATE knowledge_cards
		SET status = 'retracted', retracted_reason = $2, updated_at = now()
		WHERE card_id = $1`, cardID, body.Reason)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if tag.RowsAffected() == 0 {
		writeErr(w, http.StatusNotFound, errors.New("api: knowledge card not found"))
		return
	}
	// Retraction SOP: strip dangling related_ids references across all referencing cards.
	if _, err := tx.Exec(r.Context(), `
		UPDATE knowledge_cards
		SET related_ids = array_remove(related_ids, $1), updated_at = now()
		WHERE $1 = ANY(related_ids)`, cardID); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := tx.Commit(r.Context()); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"card_id": cardID, "status": "retracted"})
}

type cardScanner interface {
	Scan(dest ...any) error
}

func scanKnowledgeCard(row cardScanner) (map[string]any, error) {
	var cardID, cardType, title, summary, sourceURL, grade, verdict, status, retractedReason string
	var tickers, tags, relatedIDs []string
	var claims, factCheck, takeaways, boundaries []byte
	var publishedAt, expiresAt *time.Time
	var updatedAt time.Time
	if err := row.Scan(
		&cardID, &cardType, &title, &summary, &tickers, &tags,
		&sourceURL, &grade, &verdict, &claims, &factCheck,
		&takeaways, &boundaries, &relatedIDs, &publishedAt, &expiresAt,
		&status, &retractedReason, &updatedAt,
	); err != nil {
		return nil, err
	}
	var pubStr, expStr string
	if publishedAt != nil {
		pubStr = publishedAt.UTC().Format(time.RFC3339)
	}
	if expiresAt != nil {
		expStr = expiresAt.UTC().Format(time.RFC3339)
	}
	return map[string]any{
		"card_id":          cardID,
		"card_type":        cardType,
		"title":            title,
		"summary":          summary,
		"tickers":          tickers,
		"tags":             tags,
		"source_url":       sourceURL,
		"source_grade":     grade,
		"verdict":          verdict,
		"core_claims":      json.RawMessage(claims),
		"fact_check":       json.RawMessage(factCheck),
		"takeaways":        json.RawMessage(takeaways),
		"boundaries":       json.RawMessage(boundaries),
		"related_ids":      relatedIDs,
		"published_at":     pubStr,
		"expires_at":       expStr,
		"status":           status,
		"retracted_reason": retractedReason,
		"updated_at":       updatedAt.UTC().Format(time.RFC3339),
	}, nil
}
