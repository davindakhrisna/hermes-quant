-- Weekly baseline and all-time peak for the drawdown ladder.
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS week_start_equity NUMERIC(18, 2) NOT NULL DEFAULT 0;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS week_start_at TIMESTAMPTZ;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS peak_equity NUMERIC(18, 2) NOT NULL DEFAULT 0;
