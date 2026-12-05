-- Closed-trade ledger. Every exit becomes one row with its R multiple.
ALTER TABLE positions ADD COLUMN IF NOT EXISTS open_price NUMERIC(18, 5) NOT NULL DEFAULT 0;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS sl NUMERIC(18, 5) NOT NULL DEFAULT 0;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS tp NUMERIC(18, 5) NOT NULL DEFAULT 0;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS contract_size NUMERIC(18, 5) NOT NULL DEFAULT 1;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS tick_size NUMERIC(18, 5) NOT NULL DEFAULT 1;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS tick_value NUMERIC(18, 5) NOT NULL DEFAULT 1;

CREATE TABLE IF NOT EXISTS trades (
  id           BIGSERIAL PRIMARY KEY,
  workspace_id BIGINT NOT NULL REFERENCES workspaces(id),
  ticket       TEXT NOT NULL UNIQUE,
  symbol       TEXT NOT NULL,
  side         TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
  volume       NUMERIC(18, 4) NOT NULL,
  open_price   NUMERIC(18, 5) NOT NULL,
  close_price  NUMERIC(18, 5) NOT NULL,
  pnl          NUMERIC(18, 2) NOT NULL,
  r_multiple   NUMERIC(10, 4) NOT NULL,
  exit_reason  TEXT NOT NULL,
  opened_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS trades_workspace_idx ON trades (workspace_id, closed_at DESC);
