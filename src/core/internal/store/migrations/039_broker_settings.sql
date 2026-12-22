ALTER TABLE canonical_symbols
    ADD COLUMN IF NOT EXISTS manual BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS broker_settings (
    id                SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    trading_mode      TEXT NOT NULL DEFAULT 'NORMAL'
                      CHECK (trading_mode IN ('NORMAL', 'HERETIC')),
    tz_offset_seconds INTEGER NOT NULL DEFAULT 0
                      CHECK (tz_offset_seconds BETWEEN -43200 AND 50400),
    tz_dst_zone       TEXT NOT NULL DEFAULT '',
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
