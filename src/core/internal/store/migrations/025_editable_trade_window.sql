-- Trading session window is editable in place by the human. All other
-- workspace configuration fields remain immutable; change means clone.
CREATE OR REPLACE FUNCTION workspace_configs_immutable() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'UPDATE'
     AND NEW.workspace_id IS NOT DISTINCT FROM OLD.workspace_id
     AND NEW.instrument IS NOT DISTINCT FROM OLD.instrument
     AND NEW.broker_symbol IS NOT DISTINCT FROM OLD.broker_symbol
     AND NEW.timeframe IS NOT DISTINCT FROM OLD.timeframe
     AND NEW.target_wr IS NOT DISTINCT FROM OLD.target_wr
     AND NEW.target_rr IS NOT DISTINCT FROM OLD.target_rr
     AND NEW.daily_dd_pct IS NOT DISTINCT FROM OLD.daily_dd_pct
     AND NEW.strategy_family IS NOT DISTINCT FROM OLD.strategy_family
     AND NEW.params IS NOT DISTINCT FROM OLD.params
  THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'workspace_configs is immutable except the UTC trading session window';
END;
$$ LANGUAGE plpgsql;
