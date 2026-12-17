package api

import (
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"time"

	"github.com/jackc/pgx/v5"
)

func (s *Server) createNotification(w http.ResponseWriter, r *http.Request) {
	var body struct {
		WorkspaceID int64           `json:"workspace_id"`
		Kind        string          `json:"kind"`
		Text        string          `json:"text"`
		Payload     json.RawMessage `json:"payload"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.Kind == "" || body.Text == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: kind and text are required"))
		return
	}
	if len(body.Payload) == 0 {
		body.Payload = json.RawMessage(`{}`)
	}
	var id int64
	if err := s.pool.QueryRow(r.Context(), `
		INSERT INTO notifications (workspace_id, kind, text, payload, chat_id)
		VALUES (NULLIF($1, 0), $2, $3, $4,
		        COALESCE((SELECT chat_id FROM whatsapp_config WHERE id = 1), ''))
		RETURNING id`,
		body.WorkspaceID, body.Kind, body.Text, body.Payload).Scan(&id); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{"id": id, "status": "pending"})
}

func (s *Server) claimNotification(w http.ResponseWriter, r *http.Request) {
	tx, err := s.pool.Begin(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer func() { _ = tx.Rollback(r.Context()) }()

	var configuredChat string
	var verified bool
	if err := tx.QueryRow(r.Context(), `
		SELECT chat_id, verified FROM whatsapp_config WHERE id = 1`).
		Scan(&configuredChat, &verified); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if !verified {
		if err := tx.Commit(r.Context()); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"notification": nil, "blocked": "whatsapp_unverified",
		})
		return
	}

	var (
		id          int64
		workspaceID *int64
		kind, text  string
		payload     []byte
		chatID      string
		claimToken  string
	)
	err = tx.QueryRow(r.Context(), `
		WITH candidate AS (
			SELECT id FROM notifications
			WHERE (
				status = 'pending'
				OR (status = 'failed' AND attempts < 3)
				OR (status = 'sending' AND claimed_at < now() - interval '5 minutes' AND attempts < 3)
			)
			AND chat_id = $1
			ORDER BY id ASC
			LIMIT 1
			FOR UPDATE SKIP LOCKED
		)
		UPDATE notifications n
		SET status = 'sending', claimed_at = now(), attempts = attempts + 1,
		    claim_token = md5(random()::text || clock_timestamp()::text)
		FROM candidate c
		WHERE n.id = c.id
		RETURNING n.id, n.workspace_id, n.kind, n.text, n.payload, n.chat_id, n.claim_token`,
		configuredChat).
		Scan(&id, &workspaceID, &kind, &text, &payload, &chatID, &claimToken)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			if err := tx.Commit(r.Context()); err != nil {
				writeErr(w, http.StatusServiceUnavailable, err)
				return
			}
			writeJSON(w, http.StatusOK, map[string]any{"notification": nil})
			return
		}
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if err := tx.Commit(r.Context()); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"notification": map[string]any{
			"id": id, "workspace_id": workspaceID, "kind": kind, "text": text,
			"payload": json.RawMessage(payload), "chat_id": chatID,
			"claim_token": claimToken,
		},
	})
}

func (s *Server) ackNotification(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id <= 0 {
		writeErr(w, http.StatusBadRequest, errors.New("api: invalid notification id"))
		return
	}
	var body struct {
		OK         bool   `json:"ok"`
		Error      string `json:"error"`
		ClaimToken string `json:"claim_token"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if body.ClaimToken == "" {
		writeErr(w, http.StatusBadRequest, errors.New("api: claim_token is required"))
		return
	}
	tag, err := s.pool.Exec(r.Context(), `
		UPDATE notifications
		SET status = CASE WHEN $2 THEN 'sent' ELSE 'failed' END,
		    sent_at = CASE WHEN $2 THEN now() ELSE NULL END,
		    last_error = CASE WHEN $2 THEN '' ELSE $3 END,
		    claimed_at = NULL, claim_token = ''
		WHERE id = $1 AND status = 'sending' AND claim_token = $4`,
		id, body.OK, body.Error, body.ClaimToken)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if tag.RowsAffected() == 0 {
		writeErr(w, http.StatusConflict, errors.New("api: notification claim is stale or not active"))
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": id, "status": map[bool]string{true: "sent", false: "failed"}[body.OK]})
}

func (s *Server) listNotifications(w http.ResponseWriter, r *http.Request) {
	limit := 50
	if raw := r.URL.Query().Get("limit"); raw != "" {
		if parsed, err := strconv.Atoi(raw); err == nil && parsed > 0 && parsed <= 200 {
			limit = parsed
		}
	}
	rows, err := s.pool.Query(r.Context(), `
		SELECT id, workspace_id, kind, text, status, attempts, last_error, created_at, sent_at
		FROM notifications ORDER BY id DESC LIMIT $1`, limit)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0, limit)
	for rows.Next() {
		var id int64
		var workspaceID *int64
		var kind, text, status, lastError string
		var attempts int
		var createdAt time.Time
		var sentAt *time.Time
		if err := rows.Scan(&id, &workspaceID, &kind, &text, &status, &attempts, &lastError, &createdAt, &sentAt); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		item := map[string]any{
			"id": id, "workspace_id": workspaceID, "kind": kind, "text": text,
			"status": status, "attempts": attempts, "last_error": lastError,
			"created_at": createdAt.UTC().Format(time.RFC3339),
		}
		if sentAt != nil {
			item["sent_at"] = sentAt.UTC().Format(time.RFC3339)
		}
		out = append(out, item)
	}
	if err := rows.Err(); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"notifications": out})
}
