-- Cursor for processed MT5 balance/capital-operation deals. A deposit or
-- withdrawal shifts the account equity without trading PnL; the guardrail
-- baselines must shift with it or a withdrawal trips the drawdown kill switch.
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS flow_cursor_ticket BIGINT;
