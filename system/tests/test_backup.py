"""`flask backup`: sqlite3's online backup API against a WAL database."""

import sqlite3
import threading
import time
from pathlib import Path

import pytest

from app import db as database

TABLES = ["clients", "users", "opportunities", "applications", "audit_log"]
CLIENTS = "SELECT client_name, client_code FROM clients ORDER BY id"
DIRTY = ("INSERT INTO clients (client_name, client_code, primary_contact_name,"
         " primary_contact_email, created_at, updated_at)"
         " VALUES (?,?,'X','x@example.test','2026-01-01T00:00:00Z',"
         "'2026-01-01T00:00:00Z')")


def run(app, args):
    return app.test_cli_runner().invoke(args=args)


def rows(path, sql):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def counts(path, tables=TABLES):
    return {t: rows(path, f"SELECT count(*) FROM {t}")[0][0] for t in tables}  # noqa: S608


def written_path(output):
    """The path out of `Backup written to <path> (N bytes).`"""
    return Path(output.split("Backup written to ", 1)[1].rsplit(" (", 1)[0])


def test_backup_writes_a_timestamped_copy_into_gitignored_instance(app):
    out = run(app, ["backup"])
    assert out.exit_code == 0, out.output
    path = written_path(out.output)
    assert path.exists() and path.stat().st_size > 0
    # instance/backups/ — inside instance/, which .gitignore already excludes,
    # so taking a backup cannot put grantee data anywhere committable.
    assert path.parent == Path(app.instance_path) / "backups"
    # Sortable and free of characters that break a shell or Windows: db.now()
    # with the colons stripped.
    assert path.name.startswith("test-") and path.name.endswith(".sqlite3")
    stamp = path.name[len("test-"):-len(".sqlite3")]
    assert ":" not in stamp and time.strptime(stamp, "%Y-%m-%dT%H%M%SZ")


def test_backup_is_a_valid_database_with_the_source_row_counts(app):
    source = app.config["DATABASE"]
    path = written_path(run(app, ["backup"]).output)
    # A whole database in one file: the copy carries no -wal/-shm sidecar it
    # would need to be complete, which is what makes it restorable by copying
    # this single file back into place. Checked before anything opens it — the
    # copy inherits the WAL header, so a reader recreates the sidecars.
    assert not any(path.with_name(path.name + s).exists() for s in ("-wal", "-shm"))
    assert rows(path, "PRAGMA integrity_check")[0][0] == "ok"
    # Table for table, except audit_log: the command audits itself only once
    # the copy has succeeded, so the live database ends one entry ahead.
    copied, live = counts(path), counts(source)
    assert copied["audit_log"] == live["audit_log"] - 1
    assert {t: v for t, v in copied.items() if t != "audit_log"} == \
           {t: v for t, v in live.items() if t != "audit_log"}
    # Real rows round-trip, not merely their counts (and there are some).
    assert rows(path, CLIENTS) == rows(source, CLIENTS) != []


def test_backup_is_consistent_while_another_connection_holds_a_write_txn(app):
    """The reason this exists instead of `cp`: under WAL a plain copy can miss
    committed rows or tear a write that is still in flight."""
    source = app.config["DATABASE"]
    before = counts(source)
    # Put the file in WAL first, as a real install always is: get_db() sets
    # `journal_mode = WAL`, and switching journal mode needs exclusive access,
    # so it would fail against the transaction opened below. The shared test
    # template is deliberately left in rollback-journal mode.
    with app.app_context():
        assert database.get_db().execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    open_txn = threading.Event()

    def writer():
        con = sqlite3.connect(source)
        con.isolation_level = None
        con.execute("PRAGMA busy_timeout = 5000")
        con.execute("BEGIN IMMEDIATE")   # takes the write lock
        con.executemany(DIRTY, [(f"Dirty {i}", f"DIRTY{i}") for i in range(200)])
        open_txn.set()
        time.sleep(0.5)                  # hold it across the copy
        con.execute("ROLLBACK")          # never committed
        con.close()

    thread = threading.Thread(target=writer)
    thread.start()
    assert open_txn.wait(5), "writer never took the lock"
    start = time.monotonic()
    out = run(app, ["backup"])
    elapsed = time.monotonic() - start
    thread.join(10)

    assert out.exit_code == 0, out.output
    # The command's own audit write cannot commit until the writer lets go, so
    # this proves the transaction really was open across the copy rather than
    # the thread having quietly finished first.
    assert elapsed >= 0.4, f"no contention: backup returned in {elapsed:.3f}s"
    path = written_path(out.output)
    assert rows(path, "PRAGMA integrity_check")[0][0] == "ok"
    assert rows(path, "SELECT count(*) FROM clients WHERE"
                      " client_code LIKE 'DIRTY%'")[0][0] == 0
    # Committed state exactly: no uncommitted row, and none dropped either.
    assert counts(path, [t for t in TABLES if t != "audit_log"]) == \
           {t: v for t, v in before.items() if t != "audit_log"}


def test_an_explicit_out_path_is_never_overwritten(app, tmp_path):
    target = tmp_path / "existing.sqlite3"
    target.write_text("not a database")
    out = run(app, ["backup", "--out", str(target)])
    assert out.exit_code != 0 and "refusing to overwrite" in out.output
    assert target.read_text() == "not a database"      # untouched
    # --out to a free path still works, so the refusal is actionable.
    fresh = tmp_path / "fresh.sqlite3"
    assert run(app, ["backup", "--out", str(fresh)]).exit_code == 0
    assert counts(fresh)["clients"] == counts(app.config["DATABASE"])["clients"]


def test_back_to_back_backups_keep_both_files(app):
    """Two in the same second must neither fail nor clobber the first — the
    stamp is second-resolution, so this collides in practice."""
    first = written_path(run(app, ["backup"]).output)
    out = run(app, ["backup"])
    assert out.exit_code == 0, out.output
    second = written_path(out.output)
    assert first != second and first.exists() and second.exists()
    assert counts(first)["clients"] == counts(second)["clients"]


def test_a_failed_backup_leaves_no_partial_file_behind(app, tmp_path):
    target = tmp_path / "nosuchdir" / "b.sqlite3"   # sqlite cannot open it
    with app.app_context(), pytest.raises(sqlite3.OperationalError):
        database.backup(target)
    assert not target.exists()


def test_a_bad_out_path_fails_cleanly_without_a_traceback(app, tmp_path):
    """A --out under a missing directory surfaces a clean ClickException, not
    sqlite3's raw OperationalError escaping as an uncaught traceback."""
    target = tmp_path / "nosuchdir" / "b.sqlite3"   # sqlite cannot open it
    out = run(app, ["backup", "--out", str(target)])
    assert out.exit_code != 0
    assert "could not write the backup" in out.output   # a clean message...
    assert "Traceback" not in out.output                # ...not a raw traceback
    assert not target.exists()                          # and no partial file


def test_backup_audits_itself_without_a_logged_in_actor(app):
    out = run(app, ["backup"])
    path = written_path(out.output)
    with app.app_context():
        logged = database.query("SELECT * FROM audit_log WHERE entity_type='database'")
    assert len(logged) == 1
    assert logged[0]["actor_id"] is None                 # no g.user in a CLI
    assert logged[0]["action"] == "export"
    assert logged[0]["summary"] == f"database backed up to {path.name} via CLI"
    # Audited after the copy, so a backup never contains its own entry.
    assert counts(path, ["audit_log"])["audit_log"] == \
           counts(app.config["DATABASE"], ["audit_log"])["audit_log"] - 1
