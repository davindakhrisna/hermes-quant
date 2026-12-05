-- Configuration rows stay immutable, but deleting a workspace must remove its
-- configuration. Restrict the guard to UPDATE only.
DROP TRIGGER IF EXISTS workspace_configs_no_update ON workspace_configs;
CREATE TRIGGER workspace_configs_no_update
  BEFORE UPDATE ON workspace_configs
  FOR EACH ROW EXECUTE FUNCTION workspace_configs_immutable();
