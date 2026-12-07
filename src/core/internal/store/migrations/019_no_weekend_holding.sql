-- Prop-firm no-weekend-holding guardrail: blocks new entries from Friday 16:00 ET
-- through Sunday 17:00 ET (DST-aware in Go core) and auto-flattens open positions
-- starting Friday 16:45 ET (in auto mode) or alerts via Telegram (in Co-Pilot mode).

ALTER TABLE account_guardrails
    ADD COLUMN IF NOT EXISTS no_weekend_holding BOOLEAN NOT NULL DEFAULT FALSE;

UPDATE account_guardrails
SET no_weekend_holding = TRUE
WHERE profile IN ('prop-phase1', 'prop-phase2', 'prop-funded');
