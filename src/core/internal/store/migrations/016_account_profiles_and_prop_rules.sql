-- Account capital profiles (micro-cent, standard, prop-phase1/phase2/funded),
-- static vs trailing max-drawdown mode, and profit-target auto-lock.

ALTER TABLE account_guardrails
    ADD COLUMN IF NOT EXISTS profile TEXT NOT NULL DEFAULT 'standard',
    ADD COLUMN IF NOT EXISTS dd_mode TEXT NOT NULL DEFAULT 'trailing',
    ADD COLUMN IF NOT EXISTS profit_target_pct NUMERIC(6, 2) NOT NULL DEFAULT 0;

ALTER TABLE accounts
    ADD COLUMN IF NOT EXISTS initial_equity NUMERIC(18, 2);

UPDATE accounts
SET initial_equity = CASE
    WHEN peak_equity > 0 THEN peak_equity
    WHEN equity > 0 THEN equity
    ELSE NULL
END
WHERE initial_equity IS NULL;
