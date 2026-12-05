-- Live trading is an account-level, human-owned switch.
ALTER TABLE account_guardrails ADD COLUMN IF NOT EXISTS allow_live BOOLEAN NOT NULL DEFAULT false;
