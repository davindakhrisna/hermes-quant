-- Phase 3 schema. Idempotent: safe to run on every start.
CREATE TABLE IF NOT EXISTS accounts (
  id          BIGSERIAL PRIMARY KEY,
  broker      TEXT NOT NULL,
  mode        TEXT NOT NULL CHECK (mode IN ('hedging', 'netting')),
  currency    TEXT NOT NULL,
  equity      NUMERIC(18, 2) NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS account_guardrails (
  account_id    BIGINT PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
  daily_dd_pct  NUMERIC(5, 2) NOT NULL DEFAULT 3,
  weekly_dd_pct NUMERIC(5, 2) NOT NULL DEFAULT 8,
  kill_dd_pct   NUMERIC(5, 2) NOT NULL DEFAULT 20,
  max_risk_pct  NUMERIC(5, 2) NOT NULL DEFAULT 0.5,
  max_positions INT NOT NULL DEFAULT 1,
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS workspaces (
  id          BIGSERIAL PRIMARY KEY,
  name        TEXT NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('draft', 'paper', 'live', 'paused', 'killed', 'archived')),
  config_hash TEXT NOT NULL UNIQUE,
  created_by  TEXT NOT NULL,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The single-live invariant, enforced by the database itself.
CREATE UNIQUE INDEX IF NOT EXISTS one_live_workspace
  ON workspaces (status) WHERE status = 'live';

CREATE TABLE IF NOT EXISTS workspace_configs (
  workspace_id     BIGINT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
  instrument       TEXT NOT NULL,
  broker_symbol    TEXT NOT NULL,
  timeframe        TEXT NOT NULL CHECK (timeframe IN ('M1', 'M5', 'M15', 'H1', 'H4')),
  session_start_utc TEXT NOT NULL,
  session_end_utc   TEXT NOT NULL,
  target_wr        NUMERIC(5, 2) NOT NULL,
  target_rr        NUMERIC(6, 2) NOT NULL,
  strategy_family  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS intents (
  id           BIGSERIAL PRIMARY KEY,
  workspace_id BIGINT NOT NULL REFERENCES workspaces(id),
  idem_key     TEXT NOT NULL UNIQUE,
  state        TEXT NOT NULL CHECK (state IN ('proposed', 'sent', 'filled', 'rejected', 'unknown')),
  payload      JSONB NOT NULL,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS fills (
  id         BIGSERIAL PRIMARY KEY,
  intent_id  BIGINT NOT NULL REFERENCES intents(id),
  ticket     TEXT NOT NULL,
  price      NUMERIC(18, 5) NOT NULL,
  volume     NUMERIC(18, 4) NOT NULL,
  commission NUMERIC(18, 5) NOT NULL DEFAULT 0,
  swap       NUMERIC(18, 5) NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS fills_intent_idx ON fills (intent_id);

CREATE TABLE IF NOT EXISTS positions (
  id           BIGSERIAL PRIMARY KEY,
  workspace_id BIGINT NOT NULL REFERENCES workspaces(id),
  ticket       TEXT NOT NULL,
  symbol       TEXT NOT NULL,
  side         TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
  volume       NUMERIC(18, 4) NOT NULL,
  opened_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS positions_workspace_idx ON positions (workspace_id);

ALTER TABLE accounts ADD COLUMN IF NOT EXISTS day_pnl NUMERIC(18, 2) NOT NULL DEFAULT 0;
