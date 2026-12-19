-- Parallel per-instrument paper tracks, one live pointer, replay gate with
-- monotonic cursors, and human-owned gate thresholds in the account profile.

ALTER TABLE account_guardrails
    ADD COLUMN IF NOT EXISTS gate_target_trades INT NOT NULL DEFAULT 200,
    ADD COLUMN IF NOT EXISTS gate_min_expectancy_r NUMERIC(8, 4) NOT NULL DEFAULT 0.15,
    ADD COLUMN IF NOT EXISTS gate_min_profit_factor NUMERIC(8, 4) NOT NULL DEFAULT 1.3,
    ADD COLUMN IF NOT EXISTS gate_max_drawdown_r NUMERIC(8, 4) NOT NULL DEFAULT 12.0,
    ADD COLUMN IF NOT EXISTS gate_min_last50_r NUMERIC(8, 4) NOT NULL DEFAULT 0.0;

ALTER TABLE account_guardrails
    DROP CONSTRAINT IF EXISTS account_guardrails_gate_target_trades_check;
ALTER TABLE account_guardrails
    ADD CONSTRAINT account_guardrails_gate_target_trades_check
    CHECK (gate_target_trades > 0);
ALTER TABLE account_guardrails
    DROP CONSTRAINT IF EXISTS account_guardrails_gate_min_expectancy_check;
ALTER TABLE account_guardrails
    ADD CONSTRAINT account_guardrails_gate_min_expectancy_check
    CHECK (gate_min_expectancy_r >= -1 AND gate_min_expectancy_r <= 10);
ALTER TABLE account_guardrails
    DROP CONSTRAINT IF EXISTS account_guardrails_gate_min_pf_check;
ALTER TABLE account_guardrails
    ADD CONSTRAINT account_guardrails_gate_min_pf_check
    CHECK (gate_min_profit_factor >= 0 AND gate_min_profit_factor <= 100);
ALTER TABLE account_guardrails
    DROP CONSTRAINT IF EXISTS account_guardrails_gate_max_dd_check;
ALTER TABLE account_guardrails
    ADD CONSTRAINT account_guardrails_gate_max_dd_check
    CHECK (gate_max_drawdown_r > 0);
ALTER TABLE account_guardrails
    DROP CONSTRAINT IF EXISTS account_guardrails_gate_min_last50_check;
ALTER TABLE account_guardrails
    ADD CONSTRAINT account_guardrails_gate_min_last50_check
    CHECK (gate_min_last50_r >= -1 AND gate_min_last50_r <= 10);

ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS instrument TEXT NOT NULL DEFAULT '';
UPDATE workspaces w
SET instrument = c.instrument
FROM workspace_configs c
WHERE c.workspace_id = w.id AND w.instrument = '';

CREATE UNIQUE INDEX IF NOT EXISTS one_active_slot_per_instrument
    ON workspaces (instrument) WHERE status IN ('paper', 'live');

ALTER TABLE forward_trades RENAME TO replay_trades;
ALTER TABLE forward_tests RENAME TO replay_tests;
ALTER TABLE replay_trades RENAME COLUMN forward_test_id TO replay_test_id;
ALTER TABLE replay_tests RENAME COLUMN deadline_at TO window_end_ts;
ALTER INDEX IF EXISTS forward_tests_one_running RENAME TO replay_tests_one_running;
ALTER INDEX IF EXISTS forward_tests_status_deadline_idx RENAME TO replay_tests_status_window_idx;
ALTER INDEX IF EXISTS forward_trades_test_closed_idx RENAME TO replay_trades_test_closed_idx;

ALTER TABLE replay_tests
    ADD COLUMN IF NOT EXISTS profile_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS profile_hash TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS replay_cursors (
    symbol                TEXT NOT NULL,
    timeframe             TEXT NOT NULL,
    replay_cursor_ts      TIMESTAMPTZ NOT NULL,
    realtime_cursor_ts    TIMESTAMPTZ NOT NULL,
    active_replay_test_id BIGINT,
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (symbol, timeframe)
);

-- One continuous realtime paper track per workspace, including candidates and
-- the currently live workspace (parallel shadow). Each track has its own
-- notional equity snapshot so instruments can run in parallel without sharing
-- a paper balance.
CREATE TABLE IF NOT EXISTS paper_tracks (
    id               BIGSERIAL PRIMARY KEY,
    workspace_id     BIGINT NOT NULL UNIQUE REFERENCES workspaces(id) ON DELETE CASCADE,
    status           TEXT NOT NULL DEFAULT 'running'
                     CHECK (status IN ('running', 'stopped', 'cancelled')),
    start_bar_ts     TIMESTAMPTZ NOT NULL,
    last_bar_ts      TIMESTAMPTZ,
    initial_equity   NUMERIC(18, 2) NOT NULL DEFAULT 10000,
    equity           NUMERIC(18, 2) NOT NULL DEFAULT 10000,
    profile_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
    metrics          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at      TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS paper_trades (
    id          BIGSERIAL PRIMARY KEY,
    track_id    BIGINT NOT NULL REFERENCES paper_tracks(id) ON DELETE CASCADE,
    seq         INT NOT NULL,
    symbol      TEXT NOT NULL,
    side        TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    open_price  NUMERIC(18, 5) NOT NULL,
    close_price NUMERIC(18, 5) NOT NULL,
    r_multiple  NUMERIC(10, 4) NOT NULL,
    exit_reason TEXT NOT NULL,
    opened_at   TIMESTAMPTZ NOT NULL,
    closed_at   TIMESTAMPTZ NOT NULL,
    UNIQUE (track_id, seq)
);

CREATE INDEX IF NOT EXISTS paper_tracks_status_idx ON paper_tracks (status, workspace_id);
CREATE INDEX IF NOT EXISTS paper_trades_track_closed_idx ON paper_trades (track_id, closed_at, seq);

CREATE TABLE IF NOT EXISTS news_events (
    id         BIGSERIAL PRIMARY KEY,
    name       TEXT NOT NULL,
    event_at   TIMESTAMPTZ NOT NULL,
    tier       INT NOT NULL CHECK (tier IN (1, 2, 3)),
    source     TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (name, event_at, tier)
);

CREATE INDEX IF NOT EXISTS news_events_at_idx ON news_events (event_at);

CREATE TABLE IF NOT EXISTS news_calendar_coverage (
    id           BIGSERIAL PRIMARY KEY,
    source       TEXT NOT NULL DEFAULT '',
    covered_from TIMESTAMPTZ NOT NULL,
    covered_to   TIMESTAMPTZ NOT NULL,
    imported_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS news_calendar_coverage_range_idx
    ON news_calendar_coverage (covered_from, covered_to);
