-- Workspace configuration is immutable by construction: change means a new
-- workspace. This trigger makes the invariant hold even for a direct SQL
-- session, not only for the API.
CREATE OR REPLACE FUNCTION workspace_configs_immutable() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'workspace_configs is immutable; clone the workspace instead';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS workspace_configs_no_update ON workspace_configs;
CREATE TRIGGER workspace_configs_no_update
  BEFORE UPDATE OR DELETE ON workspace_configs
  FOR EACH ROW EXECUTE FUNCTION workspace_configs_immutable();
