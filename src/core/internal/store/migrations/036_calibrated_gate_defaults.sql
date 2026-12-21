ALTER TABLE account_guardrails ALTER COLUMN gate_min_expectancy_r SET DEFAULT 0.07;
UPDATE account_guardrails SET gate_min_expectancy_r = 0.07 WHERE account_id = 1 AND gate_min_expectancy_r = 0.08;
