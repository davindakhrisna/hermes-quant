-- Forward-test shadow evaluation, RSI pause/flatten, workspace lineage, and
-- bounded archived history. All promotion decisions are gated in core from
-- durable forward-test samples, never by an LLM prompt.

ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS clone_of BIGINT REFERENCES workspaces(id) ON DELETE SET NULL;
ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS paused_at TIMESTAMPTZ;
ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS pause_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;

-- Archived workspaces are terminal history; exact configs may be cloned into a
-- fresh draft with lineage while active/draft configs remain unique.
ALTER TABLE workspaces DROP CONSTRAINT IF EXISTS workspaces_config_hash_key;
CREATE UNIQUE INDEX IF NOT EXISTS workspaces_active_config_hash
  ON workspaces (config_hash) WHERE status <> 'archived';

CREATE TABLE IF NOT EXISTS forward_tests (
  id           BIGSERIAL PRIMARY KEY,
  workspace_id BIGINT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  status       TEXT NOT NULL DEFAULT 'running'
               CHECK (status IN ('running', 'passed', 'failed', 'timeout', 'cancelled')),
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  start_bar_ts TIMESTAMPTZ NOT NULL,
  deadline_at  TIMESTAMPTZ NOT NULL,
  last_bar_ts  TIMESTAMPTZ,
  metrics      JSONB NOT NULL DEFAULT '{}'::jsonb,
  reasons      JSONB NOT NULL DEFAULT '[]'::jsonb,
  error        TEXT NOT NULL DEFAULT '',
  finished_at  TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS forward_tests_one_running
  ON forward_tests (workspace_id) WHERE status = 'running';

CREATE INDEX IF NOT EXISTS forward_tests_status_deadline_idx
  ON forward_tests (status, deadline_at);

CREATE TABLE IF NOT EXISTS forward_trades (
  id              BIGSERIAL PRIMARY KEY,
  forward_test_id BIGINT NOT NULL REFERENCES forward_tests(id) ON DELETE CASCADE,
  seq             INT NOT NULL,
  symbol          TEXT NOT NULL,
  side            TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
  volume          NUMERIC(18, 4) NOT NULL,
  open_price      NUMERIC(18, 5) NOT NULL,
  close_price     NUMERIC(18, 5) NOT NULL,
  pnl             NUMERIC(18, 2) NOT NULL,
  r_multiple      NUMERIC(10, 4) NOT NULL,
  exit_reason     TEXT NOT NULL,
  opened_at       TIMESTAMPTZ NOT NULL,
  closed_at       TIMESTAMPTZ NOT NULL,
  UNIQUE (forward_test_id, seq)
);

CREATE INDEX IF NOT EXISTS forward_trades_test_closed_idx
  ON forward_trades (forward_test_id, closed_at, seq);

-- Existing drafts created before forward testing existed enter shadow evaluation
-- immediately; historical bars provide the warmup seed.
INSERT INTO forward_tests (workspace_id, created_at, start_bar_ts, deadline_at)
SELECT w.id, now(), now(), now() + interval '60 days'
FROM workspaces w
WHERE w.status IN ('draft', 'paper')
  AND NOT EXISTS (
    SELECT 1 FROM forward_tests ft
    WHERE ft.workspace_id = w.id AND ft.status = 'running'
  );
