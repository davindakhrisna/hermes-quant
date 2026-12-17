package gateway

import (
	"context"
	"encoding/json"

	"github.com/jackc/pgx/v5"
)

func notifyIfFullMode(ctx context.Context, tx pgx.Tx, workspaceID int64, kind, text string, payload any) error {
	var mode string
	if err := tx.QueryRow(ctx, `SELECT execution_mode FROM account_guardrails WHERE account_id = 1`).Scan(&mode); err != nil {
		return err
	}
	if mode != "full" {
		return nil
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `
		INSERT INTO notifications (workspace_id, kind, text, payload)
		VALUES (NULLIF($1, 0), $2, $3, $4)`,
		workspaceID, kind, text, raw)
	return err
}
