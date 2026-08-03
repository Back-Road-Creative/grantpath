"""Versioned migrations: PRAGMA user_version + ordered scripts, so a schema
change reaches an existing operator database without dropping their data."""

import sqlite3

import pytest

from app import db as database


def _migrations(tmp_path, name, sql):
    """A throwaway migration directory holding one script."""
    directory = tmp_path / f"migrations_{name[:3]}"
    directory.mkdir(exist_ok=True)
    (directory / name).write_text(sql)
    return directory


ADD_COLUMN = "ALTER TABLE clients ADD COLUMN pilot_note TEXT;"


def test_shipped_migration_set_is_well_formed():
    # Numbers parse, are unique, and are strictly ordered.
    versions = [v for v, _ in database.migration_files()]
    assert versions == sorted(set(versions))
    assert database.latest_version() == (versions[-1] if versions else 0)


def test_fresh_init_stamps_the_latest_version(app):
    with app.app_context():
        # init_db() built this database from the current schema.sql, which
        # already carries every migration's effect: stamped, not replayed.
        assert database.schema_version() == database.latest_version()
        assert database.apply_migrations() == []


def test_older_database_is_brought_forward_once(app, tmp_path):
    directory = _migrations(tmp_path, "001_add_pilot_note.sql", ADD_COLUMN)
    with app.app_context():
        database.execute("PRAGMA user_version = 0")  # a pre-migration database
        assert database.apply_migrations(directory=directory) == [1]
        assert database.schema_version() == 1
        database.execute("UPDATE clients SET pilot_note='ok'")
        # Second run is a no-op: nothing re-applied, version unchanged.
        assert database.apply_migrations(directory=directory) == []
        assert database.schema_version() == 1


def test_startup_connection_upgrades_the_database(app, tmp_path, monkeypatch):
    directory = _migrations(tmp_path, "001_add_pilot_note.sql", ADD_COLUMN)
    monkeypatch.setattr(database, "MIGRATIONS_DIR", directory)
    with app.app_context():
        database.execute("PRAGMA user_version = 0")
    database._migrated.discard(app.config["DATABASE"])
    with app.app_context():  # a fresh connection, as on an app restart
        assert database.schema_version() == 1
        assert database.one("SELECT pilot_note FROM clients") is not None


def test_failed_migration_rolls_back_whole(app, tmp_path):
    directory = _migrations(tmp_path, "001_broken.sql",
                            f"{ADD_COLUMN}\nTHIS IS NOT SQL;")
    with app.app_context():
        database.execute("PRAGMA user_version = 0")
        with pytest.raises(sqlite3.Error):
            database.apply_migrations(directory=directory)
        # Version untouched and the half-done change gone, so a re-run is safe.
        assert database.schema_version() == 0
        with pytest.raises(sqlite3.OperationalError):
            database.query("SELECT pilot_note FROM clients")


def test_migration_sql_is_never_format_substituted(app, tmp_path):
    # schema.sql goes through str.format; migrations must not, or a brace in
    # one would blow up or silently expand years after it was written.
    directory = _migrations(
        tmp_path, "001_braces.sql",
        "INSERT INTO sources (source_key, source_name, kind, created_at,"
        " updated_at) VALUES ('brace_pack', 'Pack {org_types}', 'csv',"
        " '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');")
    with app.app_context():
        database.execute("PRAGMA user_version = 0")
        assert database.apply_migrations(directory=directory) == [1]
        row = database.one("SELECT source_name FROM sources"
                           " WHERE source_key='brace_pack'")
        assert row["source_name"] == "Pack {org_types}"


# --- the shipped set, applied to a database that predates it -----------------

# The version-0 shape of the pieces the shipped migrations carry forward: no
# entity_type index, an FTS update trigger that fired on any column, no
# assist_requests queue, and none of migration 004's provenance/ownership
# columns. Undoing all of them lets apply_migrations() replay the whole set.
REWIND_TO_BASELINE = """
DROP TABLE IF EXISTS assist_requests;
DROP INDEX IF EXISTS idx_audit_entity_type;
DROP TRIGGER IF EXISTS opportunities_fts_au;
CREATE TRIGGER opportunities_fts_au AFTER UPDATE ON opportunities BEGIN
  INSERT INTO opportunities_fts(opportunities_fts, rowid, title, synopsis, funder_name)
  VALUES ('delete', old.id, old.title, old.synopsis, old.funder_name);
  INSERT INTO opportunities_fts(rowid, title, synopsis, funder_name)
  VALUES (new.id, new.title, new.synopsis, new.funder_name);
END;
ALTER TABLE checklist_items DROP COLUMN template_key;
ALTER TABLE checklist_items DROP COLUMN due_date_source;
ALTER TABLE checklist_items DROP COLUMN due_date_edited_at;
ALTER TABLE opportunities DROP COLUMN closed_reason;
ALTER TABLE generated_documents DROP COLUMN provenance;
ALTER TABLE sync_runs DROP COLUMN owner_pid;
ALTER TABLE sync_runs DROP COLUMN owner_host;
PRAGMA user_version = 0;
"""


def _trigger_sql(db):
    return db.execute("SELECT sql FROM sqlite_master WHERE type='trigger'"
                      " AND name='opportunities_fts_au'").fetchone()[0]


def _has_index(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='index'"
                      " AND name=?", (name,)).fetchone() is not None


def test_fresh_database_already_carries_the_shipped_set(app):
    with app.app_context():
        db = database.get_db()
        assert _has_index(db, "idx_audit_entity_type")
        assert database.one("SELECT 1 FROM assist_requests") is None
        assert "AFTER UPDATE OF title, synopsis, funder_name" in _trigger_sql(db)
        # Stamped at the top, so none of it is replayed on a fresh install.
        assert database.schema_version() == database.latest_version()
        assert database.apply_migrations() == []


def test_existing_database_gets_the_index_and_the_narrowed_trigger(app):
    with app.app_context():
        db = database.get_db()
        fresh_trigger = _trigger_sql(db)
        db.executescript(REWIND_TO_BASELINE)
        # A row indexed before the upgrade, to show the index survives it.
        sid = database.insert("sources", {"source_key": "legacy_pack",
                                          "source_name": "Legacy Pack",
                                          "kind": "csv"}, audit_action=None)
        database.insert("opportunities",
                        {"source_id": sid, "source_record_id": "L-1",
                         "title": "Zephyrgrant Legacy Award",
                         "funder_name": "Dept. of Numbat",
                         "synopsis": "Quorvax turbine support.",
                         "category": "other", "geography": "US",
                         "status": "posted", "first_seen": database.today(),
                         "last_seen": database.today()}, audit_action=None)
        assert not _has_index(db, "idx_audit_entity_type")
        assert "AFTER UPDATE OF" not in _trigger_sql(db)
        with pytest.raises(sqlite3.OperationalError):
            database.query("SELECT 1 FROM assist_requests")

        shipped = [version for version, _ in database.migration_files()]
        assert database.apply_migrations() == shipped
        assert database.schema_version() == database.latest_version()

        assert _has_index(db, "idx_audit_entity_type")
        # The queue table reaches a database that predates it, usable rather
        # than merely present, with its coalescing index in place.
        assert database.one("SELECT 1 FROM assist_requests") is None
        assert _has_index(db, "idx_assist_live")
        # Converged on exactly what a fresh install has, not merely something
        # equivalent — the two definitions are compared, not both parsed.
        assert _trigger_sql(db) == fresh_trigger
        # No rebuild was needed: text indexed before the upgrade still matches.
        assert database.query(
            "SELECT rowid FROM opportunities_fts WHERE opportunities_fts"
            " MATCH ?", ('"zephyrgrant"',))
        assert database.query("INSERT INTO opportunities_fts(opportunities_fts)"
                              " VALUES('integrity-check')") == []


def test_durability_pragma_is_per_connection_not_a_migration(app):
    """`synchronous` deliberately has no migration.

    Unlike journal_mode, which a migration could set once because WAL is a
    persistent property of the file, synchronous resets to FULL (2) on every
    new connection. get_db() is the only place that can hold it at NORMAL (1).
    """
    with app.app_context():
        db = database.get_db()
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    raw = sqlite3.connect(app.config["DATABASE"])
    try:
        assert raw.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert raw.execute("PRAGMA synchronous").fetchone()[0] == 2
    finally:
        raw.close()


# --- migration 004: provenance / ownership columns, applied to an old DB ------

# Every column migration 004 adds, keyed by the table it lands on.
COLUMNS_004 = {
    "checklist_items": ("template_key", "due_date_source", "due_date_edited_at"),
    "opportunities": ("closed_reason",),
    "generated_documents": ("provenance",),
    "sync_runs": ("owner_pid", "owner_host"),
}

# The inverse of migration 004: drop every column it adds and stamp the version
# back to 3, turning a fresh install into the pre-004 shape an operator database
# installed before that commit has.
REWIND_PAST_004 = """
ALTER TABLE checklist_items DROP COLUMN template_key;
ALTER TABLE checklist_items DROP COLUMN due_date_source;
ALTER TABLE checklist_items DROP COLUMN due_date_edited_at;
ALTER TABLE opportunities DROP COLUMN closed_reason;
ALTER TABLE generated_documents DROP COLUMN provenance;
ALTER TABLE sync_runs DROP COLUMN owner_pid;
ALTER TABLE sync_runs DROP COLUMN owner_host;
PRAGMA user_version = 3;
"""


def _columns(db, table):
    # pragma_table_info() is the table-valued form, so the table name is a bound
    # parameter rather than interpolated SQL.
    return {row["name"] for row in
            db.execute("SELECT name FROM pragma_table_info(?)", (table,))}


def test_existing_database_gets_the_004_columns(app):
    with app.app_context():
        db = database.get_db()
        db.executescript(REWIND_PAST_004)
        # Precondition: none of the 004 columns exist and the version predates it.
        for table, cols in COLUMNS_004.items():
            assert not _columns(db, table) & set(cols)
        assert database.schema_version() == 3

        # 004 and 005 both sit above the rewound version, so both replay.
        assert database.apply_migrations() == [4, 5]
        assert database.schema_version() == database.latest_version() == 5

        # Every new column is present on the pre-existing database.
        for table, cols in COLUMNS_004.items():
            assert set(cols) <= _columns(db, table)


# The inverse of migration 005: rebuild sync_runs with the pre-005 CHECK (no
# 'abandoned') and stamp the version back to 4, modelling an operator database
# migrated only through 004 -- whose status CHECK still refuses the new value.
REWIND_PAST_005 = """
CREATE TABLE sync_runs_pre005 (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'ok', 'failed')),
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
INSERT INTO sync_runs_pre005
    SELECT id, source_id, started_at, finished_at, status, full_sweep, added,
           updated, closed, quarantined, message, owner_pid, owner_host,
           created_at, updated_at
    FROM sync_runs;
DROP TABLE sync_runs;
ALTER TABLE sync_runs_pre005 RENAME TO sync_runs;
CREATE INDEX idx_sync_runs_source ON sync_runs(source_id);
PRAGMA user_version = 4;
"""


def _sync_runs_ddl(db):
    return db.execute("SELECT sql FROM sqlite_master WHERE type='table'"
                      " AND name='sync_runs'").fetchone()["sql"]


def test_existing_database_widens_the_status_check_for_abandoned(app):
    with app.app_context():
        db = database.get_db()
        db.executescript(REWIND_PAST_005)
        assert database.schema_version() == 4
        # Precondition: the pre-005 CHECK does not admit 'abandoned'.
        assert "abandoned" not in _sync_runs_ddl(db)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO sync_runs (source_id, started_at, status,"
                       " created_at, updated_at) SELECT id, ?, 'abandoned', ?, ?"
                       " FROM sources LIMIT 1",
                       (database.now(), database.now(), database.now()))

        # Only 005 sits above the rewound version, so that is all that replays.
        assert database.apply_migrations() == [5]
        assert database.schema_version() == database.latest_version() == 5

        # The widened CHECK now admits 'abandoned' on the pre-existing database.
        assert "abandoned" in _sync_runs_ddl(db)
        stamp = database.now()
        db.execute("INSERT INTO sync_runs (source_id, started_at, status,"
                   " created_at, updated_at) SELECT id, ?, 'abandoned', ?, ?"
                   " FROM sources LIMIT 1", (stamp, stamp, stamp))
        assert db.execute("SELECT COUNT(*) n FROM sync_runs WHERE"
                          " status='abandoned'").fetchone()["n"] == 1
