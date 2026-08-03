-- sync_runs.status gains 'abandoned' -- a run whose process died mid-sweep,
-- reaped precisely (by dead owner_pid) instead of after the 4h age threshold.
-- schema.sql builds this CHECK from spec.SYNC_STATUSES, so a fresh install
-- already accepts it; SQLite cannot ALTER a CHECK constraint, so an existing
-- database must have the table rebuilt. Run verbatim (no {} substitution), so
-- the status list is written out literally at today's values. Nothing -- no
-- foreign key, view or trigger -- references sync_runs, so the rebuild only has
-- to recreate idx_sync_runs_source. Foreign keys stay on: sync_runs' own
-- source_id reference to sources holds at every step (create, copy, drop,
-- rename), so the steps are ordered to keep it valid.
CREATE TABLE sync_runs_new (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'ok', 'failed', 'abandoned')),
    full_sweep INTEGER NOT NULL DEFAULT 0,
    added INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    closed INTEGER NOT NULL DEFAULT 0,
    quarantined INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    owner_pid INTEGER,
    owner_host TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
INSERT INTO sync_runs_new
    SELECT id, source_id, started_at, finished_at, status, full_sweep, added,
           updated, closed, quarantined, message, owner_pid, owner_host,
           created_at, updated_at
    FROM sync_runs;
DROP TABLE sync_runs;
ALTER TABLE sync_runs_new RENAME TO sync_runs;
CREATE INDEX idx_sync_runs_source ON sync_runs(source_id);
