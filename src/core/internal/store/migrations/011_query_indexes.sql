-- Indexes for the operational queries that grow with trade history.
CREATE INDEX IF NOT EXISTS trades_closed_at_idx ON trades (closed_at DESC);
CREATE INDEX IF NOT EXISTS intents_workspace_idx ON intents (workspace_id);
CREATE INDEX IF NOT EXISTS rsi_cycles_created_idx ON rsi_cycles (created_at DESC);
CREATE INDEX IF NOT EXISTS postmortems_created_idx ON postmortems (created_at DESC);
