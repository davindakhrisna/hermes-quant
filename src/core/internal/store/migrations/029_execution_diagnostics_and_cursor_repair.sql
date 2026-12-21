-- Execution-focused failure diagnostics and partial cursor consumption.

ALTER TABLE replay_trades
    ADD COLUMN IF NOT EXISTS gross_r_multiple NUMERIC(10, 4) NOT NULL DEFAULT 0;
ALTER TABLE paper_trades
    ADD COLUMN IF NOT EXISTS gross_r_multiple NUMERIC(10, 4) NOT NULL DEFAULT 0;

UPDATE replay_trades SET gross_r_multiple = r_multiple WHERE gross_r_multiple = 0;
UPDATE paper_trades SET gross_r_multiple = r_multiple WHERE gross_r_multiple = 0;

WITH latest AS (
    SELECT DISTINCT ON (c.broker_symbol, c.timeframe)
           c.broker_symbol, c.timeframe, rt.last_bar_ts
    FROM replay_tests rt
    JOIN workspace_configs c ON c.workspace_id = rt.workspace_id
    WHERE rt.status IN ('passed', 'failed', 'timeout')
      AND rt.last_bar_ts IS NOT NULL
    ORDER BY c.broker_symbol, c.timeframe, rt.id DESC
)
UPDATE replay_cursors rc
SET replay_cursor_ts = LEAST(rc.replay_cursor_ts, latest.last_bar_ts),
    updated_at = now()
FROM latest
WHERE rc.symbol = latest.broker_symbol
  AND rc.timeframe = latest.timeframe
  AND rc.active_replay_test_id IS NULL
  AND latest.last_bar_ts < rc.replay_cursor_ts;

INSERT INTO knowledge_cards
    (card_id, card_type, title, summary, tickers, tags, source_url, source_grade,
     verdict, core_claims, fact_check, takeaways, boundaries, related_ids, published_at, status)
SELECT
    'exec-replay-' || rt.id,
    'falsification_lesson',
    'Execution diagnostics: ' || c.strategy_family || ' ' || c.broker_symbol || ' ' || c.timeframe || ' historical paper failed',
    'Legacy failed historical run: n=' ||
        COALESCE((rt.metrics->>'n')::int, 0) ||
        ', net E=' || COALESCE(rt.metrics->>'expectancy_r', '0') ||
        ', PF=' || COALESCE(rt.metrics->>'profit_factor', '0') ||
        ', maxDD=' || COALESCE(rt.metrics->>'max_drawdown_r', '0') ||
        ', last50=' || COALESCE(rt.metrics->>'last50_expectancy_r', '0') ||
        '. Review execution aggressiveness, regime handling, and cost sensitivity.',
    ARRAY[c.instrument],
    ARRAY['workspace/execution-failure', c.strategy_family, 'legacy_failed'],
    'quant://replay-test/' || rt.id,
    'B',
    'mixed',
    jsonb_build_array(
        'classification=legacy_failed',
        'gate_reasons=' || COALESCE(rt.reasons::text, '[]')
    ),
    '{}'::jsonb,
    jsonb_build_array(
        'Execution-focused diagnosis only; no date-specific market causal claims are asserted.'
    ),
    jsonb_build_array(
        'Raw holdout bars and trade-by-trade data are not exposed through this card.'
    ),
    ARRAY[]::text[],
    COALESCE(rt.finished_at, now()),
    'active'
FROM replay_tests rt
JOIN workspaces w ON w.id = rt.workspace_id
JOIN workspace_configs c ON c.workspace_id = w.id
WHERE rt.status = 'failed'
  AND NOT EXISTS (
      SELECT 1 FROM knowledge_cards kc WHERE kc.card_id = 'exec-replay-' || rt.id
  )
ON CONFLICT DO NOTHING;
