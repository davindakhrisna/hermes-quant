package api

import (
	"encoding/json"
	"errors"
	"net/http"
	"strings"
	"time"
)

func (s *Server) getWhatsAppConfig(w http.ResponseWriter, r *http.Request) {
	var chatID string
	var verified bool
	var verifiedAt *time.Time
	var leadSeconds int
	err := s.pool.QueryRow(r.Context(), `
		SELECT chat_id, verified, verified_at, lead_seconds
		FROM whatsapp_config WHERE id = 1`).
		Scan(&chatID, &verified, &verifiedAt, &leadSeconds)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	out := map[string]any{
		"configured":   verified,
		"chat_id":      chatID,
		"verified":     verified,
		"lead_seconds": leadSeconds,
		"driver":       "hermes-whatsapp",
	}
	if verifiedAt != nil {
		out["verified_at"] = verifiedAt.UTC().Format(time.RFC3339)
	}
	writeJSON(w, http.StatusOK, out)
}

func (s *Server) getWhatsAppRuntime(w http.ResponseWriter, r *http.Request) {
	var chatID string
	var verified bool
	var leadSeconds int
	err := s.pool.QueryRow(r.Context(), `
		SELECT chat_id, verified, lead_seconds
		FROM whatsapp_config WHERE id = 1`).
		Scan(&chatID, &verified, &leadSeconds)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"chat_id":      chatID,
		"verified":     verified,
		"lead_seconds": leadSeconds,
	})
}

func (s *Server) saveWhatsAppConfig(w http.ResponseWriter, r *http.Request) {
	var body struct {
		ChatID      *string `json:"chat_id"`
		LeadSeconds *int    `json:"lead_seconds"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.LeadSeconds != nil && (*body.LeadSeconds < 0 || *body.LeadSeconds > 600) {
		writeErr(w, http.StatusBadRequest, errors.New("api: lead_seconds must be 0..600"))
		return
	}
	tx, err := s.pool.Begin(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer func() { _ = tx.Rollback(r.Context()) }()

	var curChat string
	var curVerified bool
	var curLead int
	if err := tx.QueryRow(r.Context(), `
		SELECT chat_id, verified, lead_seconds
		FROM whatsapp_config WHERE id = 1 FOR UPDATE`).
		Scan(&curChat, &curVerified, &curLead); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	finalChat := curChat
	if body.ChatID != nil {
		finalChat = strings.TrimSpace(*body.ChatID)
	}
	finalLead := curLead
	if body.LeadSeconds != nil {
		finalLead = *body.LeadSeconds
	}
	changed := finalChat != curChat
	finalVerified := curVerified
	if changed {
		finalVerified = false
		if _, err := tx.Exec(r.Context(), `
			UPDATE whatsapp_config
			SET chat_id = $1, lead_seconds = $2, verified = false, verified_at = NULL, updated_at = now()
			WHERE id = 1`, finalChat, finalLead); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		if _, err := tx.Exec(r.Context(), `
			UPDATE account_guardrails SET execution_mode = 'auto', updated_at = now()
			WHERE account_id = 1 AND execution_mode IN ('assist', 'full')`); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		if _, err := tx.Exec(r.Context(), `
			UPDATE notifications
			SET status = 'failed', attempts = 3, last_error = 'whatsapp target changed',
			    claimed_at = NULL, claim_token = ''
			WHERE status IN ('pending', 'sending') OR (status = 'failed' AND attempts < 3)`); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	} else if _, err := tx.Exec(r.Context(), `
		UPDATE whatsapp_config
		SET chat_id = $1, lead_seconds = $2, verified = $3, updated_at = now()
		WHERE id = 1`, finalChat, finalLead, finalVerified); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := tx.Commit(r.Context()); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	s.getWhatsAppConfig(w, r)
}

func (s *Server) markWhatsAppVerified(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Verified bool `json:"verified"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.Verified {
		if _, err := s.pool.Exec(r.Context(), `
			UPDATE whatsapp_config
			SET verified = true, verified_at = now(), updated_at = now()
			WHERE id = 1`); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	} else {
		if _, err := s.pool.Exec(r.Context(), `
			UPDATE whatsapp_config
			SET verified = false, verified_at = NULL, updated_at = now()
			WHERE id = 1`); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		if _, err := s.pool.Exec(r.Context(), `
			UPDATE account_guardrails SET execution_mode = 'auto', updated_at = now()
			WHERE account_id = 1 AND execution_mode IN ('assist', 'full')`); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		if _, err := s.pool.Exec(r.Context(), `
			UPDATE notifications
			SET status = 'failed', attempts = 3, last_error = 'whatsapp verification revoked',
			    claimed_at = NULL, claim_token = ''
			WHERE status IN ('pending', 'sending') OR (status = 'failed' AND attempts < 3)`); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	s.getWhatsAppConfig(w, r)
}
