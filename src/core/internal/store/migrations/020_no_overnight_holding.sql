-- Daily pre-close / no-overnight-holding guardrail: blocks new entries from
-- 16:00 ET through 18:00 ET (DST-aware America/New_York, matching USTEC/XAUUSD
-- 17:00 ET daily market close / MT5 00:00 server rollover) and auto-flattens
-- open positions starting 16:45 ET (15 minutes before close) in auto mode or
-- sends a Telegram reminder in Co-Pilot mode.

ALTER TABLE account_guardrails
    ADD COLUMN IF NOT EXISTS no_overnight_holding BOOLEAN NOT NULL DEFAULT FALSE;
