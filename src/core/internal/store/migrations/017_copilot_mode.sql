-- Co-Pilot execution mode ('auto' vs 'copilot') and persistent actionable
-- trade signals table (zero automatic MT5 order_send when execution_mode='copilot').

ALTER TABLE account_guardrails
    ADD COLUMN IF NOT EXISTS execution_mode TEXT NOT NULL DEFAULT 'auto';

CREATE TABLE IF NOT EXISTS copilot_signals (
    id           BIGSERIAL PRIMARY KEY,
    workspace_id BIGINT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    bar_ts       BIGINT NOT NULL,
    symbol       TEXT NOT NULL,
    timeframe    TEXT NOT NULL,
    side         TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    entry_price  NUMERIC(18, 6) NOT NULL,
    sl           NUMERIC(18, 6) NOT NULL,
    tp           NUMERIC(18, 6) NOT NULL DEFAULT 0,
    volume       NUMERIC(14, 6) NOT NULL,
    risk_pct     NUMERIC(6, 3) NOT NULL,
    macro_note   TEXT NOT NULL DEFAULT '',
    rationale    TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'acknowledged', 'dismissed')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at   TIMESTAMPTZ,
    UNIQUE (workspace_id, bar_ts, side)
);

CREATE INDEX IF NOT EXISTS idx_copilot_signals_created ON copilot_signals (created_at DESC);
