-- Index behind the audit screen's entity filter and the DISTINCT that builds
-- its dropdown; without it both scan the whole log on every render.
--
-- It was added to schema.sql on its own, which only covers fresh installs:
-- schema.sql runs at init-db and never again, so no database installed before
-- that commit has this index. This carries it to those.
CREATE INDEX IF NOT EXISTS idx_audit_entity_type ON audit_log(entity_type);
