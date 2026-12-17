-- WhatsApp notifications through Hermes' own platform connection, three
-- execution modes (auto / assist / full), and a durable outbox for trade and
-- signal messages.

UPDATE account_guardrails SET execution_mode = 'assist' WHERE execution_mode = 'copilot';

CREATE TABLE IF NOT EXISTS whatsapp_config (
    id           INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    chat_id      TEXT NOT NULL DEFAULT '',
    verified     BOOLEAN NOT NULL DEFAULT false,
    verified_at  TIMESTAMPTZ,
    lead_seconds INT NOT NULL DEFAULT 180,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO whatsapp_config (id) VALUES (1) ON CONFLICT DO NOTHING;

-- If an old profile was left on an unverified legacy mode, fail safe to auto.
UPDATE account_guardrails
SET execution_mode = 'auto'
WHERE execution_mode IN ('assist', 'full')
  AND COALESCE((SELECT verified FROM whatsapp_config WHERE id = 1), false) = false;

CREATE TABLE IF NOT EXISTS notifications (
    id           BIGSERIAL PRIMARY KEY,
    workspace_id BIGINT,
    kind         TEXT NOT NULL,
    text         TEXT NOT NULL,
    payload      JSONB NOT NULL DEFAULT '{}'::jsonb,
    chat_id      TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'sending', 'sent', 'failed')),
    attempts     INT NOT NULL DEFAULT 0,
    claim_token  TEXT NOT NULL DEFAULT '',
    last_error   TEXT NOT NULL DEFAULT '',
    claimed_at   TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at      TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS notifications_pending_idx
  ON notifications (status, id);
