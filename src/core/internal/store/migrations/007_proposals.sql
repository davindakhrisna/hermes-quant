-- Strategy parameters live inside the immutable workspace config.
ALTER TABLE workspace_configs ADD COLUMN IF NOT EXISTS params JSONB NOT NULL DEFAULT '{}'::jsonb;

-- A proposal is a quarantined candidate. Only a human promotes it, and
-- promotion creates a draft workspace rather than mutating a live one.
CREATE TABLE IF NOT EXISTS proposals (
  id                   BIGSERIAL PRIMARY KEY,
  workspace_id         BIGINT NOT NULL REFERENCES workspaces(id),
  config               JSONB NOT NULL,
  config_hash          TEXT NOT NULL,
  metrics              JSONB NOT NULL DEFAULT '{}'::jsonb,
  status               TEXT NOT NULL DEFAULT 'quarantined' CHECK (status IN ('quarantined', 'promoted', 'rejected')),
  created_workspace_id BIGINT,
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at           TIMESTAMPTZ,
  UNIQUE (workspace_id, config_hash)
);
