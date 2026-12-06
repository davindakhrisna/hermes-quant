ALTER TABLE workspace_configs
  ADD COLUMN IF NOT EXISTS daily_dd_pct numeric(5,2) NOT NULL DEFAULT 20;

ALTER TABLE account_guardrails
  ALTER COLUMN daily_dd_pct SET DEFAULT 20;

UPDATE account_guardrails SET daily_dd_pct = 20 WHERE daily_dd_pct = 3;
