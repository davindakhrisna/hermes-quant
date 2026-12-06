-- Singleton Telegram bot notification settings for Co-Pilot mode.
-- Co-Pilot execution_mode is code-gated on verified = true (Hard Invariant #8).

CREATE TABLE IF NOT EXISTS telegram_config (
    id           INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    bot_token    TEXT NOT NULL DEFAULT '',
    chat_id      TEXT NOT NULL DEFAULT '',
    verified     BOOLEAN NOT NULL DEFAULT false,
    verified_at  TIMESTAMPTZ,
    lead_seconds INT NOT NULL DEFAULT 180,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO telegram_config (id) VALUES (1) ON CONFLICT DO NOTHING;

-- If Co-Pilot mode was somehow enabled without a verified Telegram bot, fail safe to auto.
UPDATE account_guardrails SET execution_mode = 'auto' WHERE account_id = 1 AND execution_mode = 'copilot';
