CREATE TABLE IF NOT EXISTS mt5_instances (
    id                BIGSERIAL PRIMARY KEY,
    slug              TEXT NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{0,23}$'),
    name              TEXT NOT NULL,
    container_name    TEXT NOT NULL UNIQUE,
    host              TEXT NOT NULL UNIQUE,
    rpyc_port         INT NOT NULL DEFAULT 8001 CHECK (rpyc_port BETWEEN 1 AND 65535),
    gui_port          INT NOT NULL DEFAULT 8091 CHECK (gui_port BETWEEN 1 AND 65535),
    vnc_port          INT NOT NULL DEFAULT 3000 CHECK (vnc_port BETWEEN 1 AND 65535),
    volume_name       TEXT NOT NULL DEFAULT '',
    is_primary        BOOLEAN NOT NULL DEFAULT FALSE,
    enabled           BOOLEAN NOT NULL DEFAULT TRUE,
    trading_mode      TEXT NOT NULL DEFAULT 'NORMAL' CHECK (trading_mode IN ('NORMAL', 'HERETIC')),
    tz_offset_seconds INT NOT NULL DEFAULT 0 CHECK (tz_offset_seconds BETWEEN -43200 AND 50400),
    tz_dst_zone       TEXT NOT NULL DEFAULT '',
    broker_login      BIGINT,
    broker_server     TEXT NOT NULL DEFAULT '',
    currency          TEXT NOT NULL DEFAULT 'USD',
    balance           NUMERIC(18, 2) NOT NULL DEFAULT 0,
    equity            NUMERIC(18, 2) NOT NULL DEFAULT 0,
    margin_free       NUMERIC(18, 2) NOT NULL DEFAULT 0,
    leverage          INT NOT NULL DEFAULT 0,
    day_start_equity  NUMERIC(18, 2) NOT NULL DEFAULT 0,
    day_start_at      TIMESTAMPTZ,
    day_pnl           NUMERIC(18, 2) NOT NULL DEFAULT 0,
    peak_equity       NUMERIC(18, 2) NOT NULL DEFAULT 0,
    halted            BOOLEAN NOT NULL DEFAULT FALSE,
    halt_reason       TEXT NOT NULL DEFAULT '',
    max_risk_pct      NUMERIC(5, 2) CHECK (max_risk_pct IS NULL OR (max_risk_pct > 0 AND max_risk_pct <= 10)),
    daily_dd_pct      NUMERIC(5, 2) CHECK (daily_dd_pct IS NULL OR (daily_dd_pct > 0 AND daily_dd_pct <= 50)),
    kill_dd_pct       NUMERIC(5, 2) CHECK (kill_dd_pct IS NULL OR (kill_dd_pct > 0 AND kill_dd_pct <= 90)),
    last_sync_at      TIMESTAMPTZ,
    last_error        TEXT NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS one_primary_mt5_instance
    ON mt5_instances (is_primary) WHERE is_primary = TRUE;

INSERT INTO mt5_instances (
    slug, name, container_name, host, rpyc_port, gui_port, vnc_port,
    volume_name, is_primary, enabled, trading_mode
)
VALUES (
    'primary', 'Primary MT5', 'mt5', 'mt5', 8001, 8091, 3000,
    '', TRUE, TRUE,
    COALESCE((SELECT trading_mode FROM broker_settings WHERE id = 1), 'NORMAL')
)
ON CONFLICT (slug) DO NOTHING;

CREATE OR REPLACE FUNCTION prevent_primary_mt5_mutation() RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'DELETE' AND OLD.is_primary THEN
        RAISE EXCEPTION 'primary MT5 instance cannot be deleted';
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.is_primary AND NOT NEW.is_primary THEN
        RAISE EXCEPTION 'primary MT5 instance cannot be demoted';
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_prevent_primary_mt5_mutation ON mt5_instances;
CREATE TRIGGER trg_prevent_primary_mt5_mutation
    BEFORE DELETE OR UPDATE ON mt5_instances
    FOR EACH ROW EXECUTE FUNCTION prevent_primary_mt5_mutation();

CREATE TABLE IF NOT EXISTS mt5_instance_executions (
    id              BIGSERIAL PRIMARY KEY,
    instance_id     BIGINT NOT NULL REFERENCES mt5_instances(id) ON DELETE CASCADE,
    intent_id       BIGINT REFERENCES intents(id) ON DELETE SET NULL,
    primary_ticket  TEXT NOT NULL DEFAULT '',
    idem_key        TEXT NOT NULL,
    workspace_id    BIGINT REFERENCES workspaces(id) ON DELETE SET NULL,
    instrument      TEXT NOT NULL DEFAULT '',
    symbol          TEXT NOT NULL DEFAULT '',
    side            TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    volume          NUMERIC(18, 4) NOT NULL DEFAULT 0,
    ticket          TEXT NOT NULL DEFAULT '',
    open_price      NUMERIC(18, 5) NOT NULL DEFAULT 0,
    sl              NUMERIC(18, 5) NOT NULL DEFAULT 0,
    tp              NUMERIC(18, 5) NOT NULL DEFAULT 0,
    state           TEXT NOT NULL CHECK (state IN ('pending', 'open', 'closed', 'rejected', 'failed', 'skipped', 'unknown')),
    error_message   TEXT NOT NULL DEFAULT '',
    close_price     NUMERIC(18, 5),
    profit          NUMERIC(18, 2),
    opened_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at       TIMESTAMPTZ,
    UNIQUE (instance_id, idem_key)
);

CREATE INDEX IF NOT EXISTS mt5_instance_executions_primary_ticket_idx
    ON mt5_instance_executions (primary_ticket) WHERE state = 'open';
CREATE INDEX IF NOT EXISTS mt5_instance_executions_instance_state_idx
    ON mt5_instance_executions (instance_id, state);
