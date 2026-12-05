-- Phase 2/6: market data, halts, account sync.
CREATE TABLE IF NOT EXISTS bars (
  symbol    TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  ts        TIMESTAMPTZ NOT NULL,
  open      NUMERIC(18, 5) NOT NULL,
  high      NUMERIC(18, 5) NOT NULL,
  low       NUMERIC(18, 5) NOT NULL,
  close     NUMERIC(18, 5) NOT NULL,
  volume    BIGINT NOT NULL,
  PRIMARY KEY (symbol, timeframe, ts)
);

CREATE TABLE IF NOT EXISTS halts (
  id         BIGSERIAL PRIMARY KEY,
  reason     TEXT NOT NULL,
  source     TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  cleared_at TIMESTAMPTZ
);

ALTER TABLE accounts ADD COLUMN IF NOT EXISTS halted BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS balance NUMERIC(18, 2) NOT NULL DEFAULT 0;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS day_start_equity NUMERIC(18, 2) NOT NULL DEFAULT 0;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS day_start_at TIMESTAMPTZ;
