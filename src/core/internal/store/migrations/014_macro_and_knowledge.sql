-- Phase 3: Macro bias snapshots and structured Knowledge Cards (Hybrid RAG SSOT).

CREATE TABLE IF NOT EXISTS macro_bias_snapshots (
  id                BIGSERIAL PRIMARY KEY,
  instrument        TEXT NOT NULL CHECK (instrument IN ('BTCUSD', 'USTEC', 'XAUUSD')),
  directional_bias  NUMERIC(6, 4) NOT NULL CHECK (directional_bias >= -1 AND directional_bias <= 1),
  regime            TEXT NOT NULL,
  vsi_regime        TEXT NOT NULL DEFAULT 'normal',
  confidence        NUMERIC(5, 4) NOT NULL DEFAULT 0 CHECK (confidence >= 0 AND confidence <= 1),
  fomc_implied      JSONB NOT NULL DEFAULT '{}'::jsonb,
  derivatives       JSONB NOT NULL DEFAULT '{}'::jsonb,
  evidence_card_ids TEXT[] NOT NULL DEFAULT '{}',
  rationale         TEXT NOT NULL DEFAULT '',
  computed_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  valid_until       TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_macro_bias_instrument_time
  ON macro_bias_snapshots (instrument, computed_at DESC);

CREATE TABLE IF NOT EXISTS knowledge_cards (
  card_id          TEXT PRIMARY KEY,
  card_type        TEXT NOT NULL CHECK (card_type IN (
                     'macro_event', 'market_regime', 'trade_postmortem',
                     'strategy_hypothesis', 'falsification_lesson'
                   )),
  title            TEXT NOT NULL,
  summary          TEXT NOT NULL,
  tickers          TEXT[] NOT NULL DEFAULT '{}',
  tags             TEXT[] NOT NULL DEFAULT '{}',
  source_url       TEXT NOT NULL DEFAULT '',
  source_grade     TEXT NOT NULL CHECK (source_grade IN ('S', 'A', 'B', 'C', 'D', 'E')),
  verdict          TEXT NOT NULL CHECK (verdict IN ('supported', 'contradicted', 'mixed', 'insufficient')),
  core_claims      JSONB NOT NULL DEFAULT '[]'::jsonb,
  fact_check       JSONB NOT NULL DEFAULT '{}'::jsonb,
  takeaways        JSONB NOT NULL DEFAULT '[]'::jsonb,
  boundaries       JSONB NOT NULL DEFAULT '[]'::jsonb,
  related_ids      TEXT[] NOT NULL DEFAULT '{}',
  published_at     TIMESTAMPTZ,
  expires_at       TIMESTAMPTZ,
  status           TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retracted')),
  retracted_reason TEXT NOT NULL DEFAULT '',
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_knowledge_cards_active_type
  ON knowledge_cards (status, card_type, published_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_cards_active_source_url
  ON knowledge_cards (source_url)
  WHERE source_url <> '' AND status = 'active';
