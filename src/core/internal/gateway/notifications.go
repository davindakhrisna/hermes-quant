package gateway

import (
	"context"
	"encoding/json"
	"log"
	"time"
)

// notifyIfFullMode queues a WhatsApp outbox row after the authoritative trade
// transaction commits. Notification failures are logged loudly but never roll
// back a broker fill or a recorded close.
func (g *Gateway) notifyIfFullMode(ctx context.Context, workspaceID int64, kind, text string, payload any) {
	var mode string
	if err := g.pool.QueryRow(ctx, `SELECT execution_mode FROM account_guardrails WHERE account_id = 1`).Scan(&mode); err != nil {
		log.Printf("gateway: notification mode lookup failed: %v", err)
		return
	}
	if mode != "full" {
		return
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		log.Printf("gateway: notification payload marshal failed: %v", err)
		return
	}
	if _, err := g.pool.Exec(ctx, `
		INSERT INTO notifications (workspace_id, kind, text, payload, chat_id)
		VALUES (NULLIF($1, 0), $2, $3, $4,
		        COALESCE((SELECT chat_id FROM whatsapp_config WHERE id = 1), ''))`,
		workspaceID, kind, text, raw); err != nil {
		log.Printf("gateway: notification enqueue failed (%s): %v", kind, err)
	}
}

func notifyCtx(ctx context.Context) (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
}
