-- Ensure archived-history pruning can delete a cloned source without tripping
-- the lineage FK. Fresh installs already get SET NULL from migration 021.
ALTER TABLE workspaces DROP CONSTRAINT IF EXISTS workspaces_clone_of_fkey;
ALTER TABLE workspaces
  ADD CONSTRAINT workspaces_clone_of_fkey
  FOREIGN KEY (clone_of) REFERENCES workspaces(id) ON DELETE SET NULL;
