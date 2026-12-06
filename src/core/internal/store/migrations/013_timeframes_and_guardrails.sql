-- Phase 1 foundation: expand allowed timeframes (M30, D1), add consecutive-loss
-- guardrail, and persist actual broker commission & swap on closed trades.

ALTER TABLE workspace_configs
  DROP CONSTRAINT IF EXISTS workspace_configs_timeframe_check;

ALTER TABLE workspace_configs
  ADD CONSTRAINT workspace_configs_timeframe_check
  CHECK (timeframe IN ('M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1'));

ALTER TABLE account_guardrails
  ADD COLUMN IF NOT EXISTS max_consec_losses INT NOT NULL DEFAULT 0;

ALTER TABLE trades
  ADD COLUMN IF NOT EXISTS commission NUMERIC(18, 5) NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS swap       NUMERIC(18, 5) NOT NULL DEFAULT 0;
