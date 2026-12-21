ALTER TABLE account_guardrails ALTER COLUMN allow_live SET DEFAULT true;
ALTER TABLE account_guardrails ALTER COLUMN gate_min_expectancy_r SET DEFAULT 0.08;
ALTER TABLE account_guardrails ALTER COLUMN gate_min_profit_factor SET DEFAULT 1.15;
ALTER TABLE account_guardrails ALTER COLUMN gate_max_drawdown_r SET DEFAULT 18.0;
ALTER TABLE account_guardrails ALTER COLUMN gate_min_last50_r SET DEFAULT 0.0;
