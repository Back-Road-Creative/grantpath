-- Scope the FTS update trigger to the three columns opportunities_fts holds.
-- It previously fired on any UPDATE to opportunities, so every sync's
-- last_seen bump re-tokenized the full synopsis of every row it saw — by far
-- the most common write this table takes, and one that never touches text the
-- index stores.
--
-- No 'rebuild' of opportunities_fts is needed, and none is done here. This
-- changes only *when* the trigger fires, never what it writes: the updates
-- that still fire write the same delete-then-insert of the same three
-- columns, and the updates that no longer fire cannot have changed an indexed
-- column, so every entry the index already holds stays correct. Rebuilding
-- would be a no-op that re-tokenizes the entire catalog for nothing.
--
-- Kept byte-identical to the trigger in schema.sql so a migrated database and
-- a fresh one hold the same definition in sqlite_master.
DROP TRIGGER IF EXISTS opportunities_fts_au;
CREATE TRIGGER opportunities_fts_au
AFTER UPDATE OF title, synopsis, funder_name ON opportunities BEGIN
  INSERT INTO opportunities_fts(opportunities_fts, rowid, title, synopsis, funder_name)
  VALUES ('delete', old.id, old.title, old.synopsis, old.funder_name);
  INSERT INTO opportunities_fts(rowid, title, synopsis, funder_name)
  VALUES (new.id, new.title, new.synopsis, new.funder_name);
END;
