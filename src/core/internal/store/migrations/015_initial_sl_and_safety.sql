-- Preserve initial_sl separately from mutable sl so BE/trailing stop updates
-- never corrupt 1R calculations (Hard Invariant #6). Also widen tick precision
-- for cent/crypto symbols and prevent duplicate open-position rows per ticket.

ALTER TABLE positions ADD COLUMN IF NOT EXISTS initial_sl NUMERIC(18, 6);
UPDATE positions SET initial_sl = sl WHERE initial_sl IS NULL;

ALTER TABLE positions
    ALTER COLUMN tick_size TYPE NUMERIC(18, 8),
    ALTER COLUMN tick_value TYPE NUMERIC(18, 8);

CREATE UNIQUE INDEX IF NOT EXISTS positions_ticket_uniq ON positions (ticket);
