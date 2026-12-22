-- Remove legacy demo-broker alias rows now that every workspace resolves its
-- broker symbol through canonical_symbols. workspace_configs itself stays
-- immutable; runtime reads resolve stored suffix aliases to the current
-- canonical broker symbol.

DELETE FROM bars b
USING canonical_symbols cs
WHERE cs.broker_symbol IS NOT NULL
  AND btrim(cs.broker_symbol) <> ''
  AND b.symbol <> cs.broker_symbol
  AND upper(b.symbol) ~ (
      '^' || upper(cs.canonical) ||
      '(M|C|MC|ECN|RAW|PRO|Z|R|STD|STANDARD|MINI|MICRO|CASH|[123])$'
  );

DELETE FROM replay_cursors rc
USING canonical_symbols cs
WHERE cs.broker_symbol IS NOT NULL
  AND btrim(cs.broker_symbol) <> ''
  AND rc.symbol <> cs.broker_symbol
  AND upper(rc.symbol) ~ (
      '^' || upper(cs.canonical) ||
      '(M|C|MC|ECN|RAW|PRO|Z|R|STD|STANDARD|MINI|MICRO|CASH|[123])$'
  );

UPDATE paper_trades pt
SET symbol = btrim(cs.broker_symbol)
FROM canonical_symbols cs
WHERE cs.broker_symbol IS NOT NULL
  AND btrim(cs.broker_symbol) <> ''
  AND pt.symbol <> cs.broker_symbol
  AND upper(pt.symbol) ~ (
      '^' || upper(cs.canonical) ||
      '(M|C|MC|ECN|RAW|PRO|Z|R|STD|STANDARD|MINI|MICRO|CASH|[123])$'
  );

UPDATE replay_trades rt
SET symbol = btrim(cs.broker_symbol)
FROM canonical_symbols cs
WHERE cs.broker_symbol IS NOT NULL
  AND btrim(cs.broker_symbol) <> ''
  AND rt.symbol <> cs.broker_symbol
  AND upper(rt.symbol) ~ (
      '^' || upper(cs.canonical) ||
      '(M|C|MC|ECN|RAW|PRO|Z|R|STD|STANDARD|MINI|MICRO|CASH|[123])$'
  );
