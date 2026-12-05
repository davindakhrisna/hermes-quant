-- One row per recursive self-improvement cycle. Promotion is automatic: the
-- cycle creates a draft workspace; a human only chooses which workspace runs.
CREATE TABLE IF NOT EXISTS rsi_cycles (
  id                   BIGSERIAL PRIMARY KEY,
  live_workspace_id    BIGINT NOT NULL,
  sample_size          INT NOT NULL,
  win_rate             NUMERIC(6, 2) NOT NULL,
  target_wr            NUMERIC(6, 2) NOT NULL,
  evidence             JSONB NOT NULL DEFAULT '{}'::jsonb,
  candidate_config     JSONB NOT NULL,
  created_workspace_id BIGINT,
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
