CREATE TABLE IF NOT EXISTS canonical_symbols (
    canonical     TEXT PRIMARY KEY,
    broker_symbol TEXT,
    description   TEXT NOT NULL DEFAULT '',
    contract_size DOUBLE PRECISION NOT NULL DEFAULT 0,
    tick_size     DOUBLE PRECISION NOT NULL DEFAULT 0,
    tick_value    DOUBLE PRECISION NOT NULL DEFAULT 0,
    volume_min    DOUBLE PRECISION NOT NULL DEFAULT 0,
    volume_max    DOUBLE PRECISION NOT NULL DEFAULT 0,
    volume_step   DOUBLE PRECISION NOT NULL DEFAULT 0,
    digits        INT NOT NULL DEFAULT 0,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO canonical_symbols (canonical) VALUES
    ('BTCUSD'), ('USTEC'), ('XAUUSD')
ON CONFLICT (canonical) DO NOTHING;

ALTER TABLE workspaces
    ADD COLUMN IF NOT EXISTS auto_generated BOOLEAN NOT NULL DEFAULT FALSE;
