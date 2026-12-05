-- One postmortem per closed trade. The classifier runs in the research plane;
-- this table is the durable record the agent and dashboard read.
CREATE TABLE IF NOT EXISTS postmortems (
  ticket          TEXT PRIMARY KEY,
  workspace_id    BIGINT,
  category        TEXT NOT NULL,
  pnl_r           NUMERIC(10, 4) NOT NULL,
  rewrite_allowed BOOLEAN NOT NULL DEFAULT false,
  evidence        JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
