-- Unified evaluation ledger support: live activation boundary, visible open
-- paper position, and permanent per-dataset RSI trial history.

ALTER TABLE workspaces
    ADD COLUMN IF NOT EXISTS live_activated_at TIMESTAMPTZ;

UPDATE workspaces w
SET live_activated_at = COALESCE(
    (SELECT min(t.opened_at) FROM trades t WHERE t.workspace_id = w.id),
    w.created_at
)
WHERE w.status = 'live' AND w.live_activated_at IS NULL;

ALTER TABLE paper_tracks
    ADD COLUMN IF NOT EXISTS open_position JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE paper_tracks DROP CONSTRAINT IF EXISTS paper_tracks_workspace_id_key;
CREATE UNIQUE INDEX IF NOT EXISTS paper_tracks_one_running
    ON paper_tracks (workspace_id) WHERE status = 'running';

ALTER TABLE rsi_cycles
    ADD COLUMN IF NOT EXISTS instrument TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS timeframe TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS config_hash TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS outcome TEXT NOT NULL DEFAULT '';

UPDATE rsi_cycles c
SET instrument = wc.instrument,
    timeframe = wc.timeframe
FROM workspace_configs wc
WHERE wc.workspace_id = c.live_workspace_id
  AND c.instrument = '';
