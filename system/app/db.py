"""Database layer: sqlite3 connection, schema init, transactions, audit writer,
query helpers."""

import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from flask import current_app, g

from . import spec


def _quoted(values):
    return ",".join(f"'{v}'" for v in values)


SCHEMA_SUBS = {
    "roles": _quoted(spec.ROLE_KEYS),
    "client_roles": _quoted(spec.CLIENT_ROLES),
    "audit_actions": _quoted(spec.AUDIT_ACTIONS),
    "opp_statuses": _quoted(spec.OPP_STATUSES),
    "source_kinds": _quoted(spec.SOURCE_KINDS),
    "sync_statuses": _quoted(spec.SYNC_STATUSES),
    "org_types": _quoted(spec.ORG_TYPE_KEYS),
    "focus_areas": _quoted(spec.FOCUS_AREA_KEYS),
    "geographies": _quoted(spec.GEOGRAPHIES),
    "amount_bands": _quoted(spec.AMOUNT_BAND_KEYS),
    "certifications": _quoted(spec.CERTIFICATION_KEYS),
    "app_stages": _quoted(spec.APP_STAGE_KEYS),
    "checklist_kinds": _quoted(spec.CHECKLIST_KINDS),
    "checklist_statuses": _quoted(spec.CHECKLIST_STATUSES),
    "gen_doc_types": _quoted(spec.GEN_DOC_TYPE_KEYS),
}


MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_NAME = re.compile(r"^(\d{3})_.+\.sql$")

# Database paths this process has already brought up to date. Upgrading is a
# startup concern, not a per-request one: the check runs once per database per
# process, on the first connection opened to it.
_migrated = set()


def now(offset_seconds=0):
    """A UTC stamp in the one format every stored timestamp uses. offset_seconds
    shifts the instant — a negative value stamps the past (e.g. a staleness
    cutoff) — while the default reproduces the bare now() byte for byte."""
    stamp = datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def today():
    """The operator's local calendar date — the single date basis for every
    due-date comparison. Stored timestamps stay UTC (now())."""
    return date.today().isoformat()


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.isolation_level = None  # autocommit; transaction() opts in explicitly
        g.db.execute("PRAGMA foreign_keys = ON")
        # Before journal_mode: the switch into WAL takes a brief exclusive
        # lock, and without the timeout in effect it fails instead of waiting.
        g.db.execute("PRAGMA busy_timeout = 5000")
        g.db.execute("PRAGMA journal_mode = WAL")
        # Set here, on every connection, and deliberately not as a migration:
        # journal_mode is a persistent property of the database file, but
        # synchronous is per-connection and resets to FULL each time one opens.
        # WAL + NORMAL is the standard durable-enough pairing — a commit still
        # survives a process crash; only an OS crash or power loss can lose the
        # most recent commits, at the cost of an fsync per commit otherwise.
        g.db.execute("PRAGMA synchronous = NORMAL")
        _ensure_migrated(g.db)
    return g.db


@contextmanager
def transaction():
    """Make a multi-statement mutation atomic (all-or-nothing).

    Opens BEGIN IMMEDIATE — taking the write lock up front, so a read inside
    the block cannot interleave with another writer — then commits on success
    and rolls back on any exception. Nested calls join the outer transaction.
    """
    db = get_db()
    if getattr(g, "txn_depth", 0) > 0:
        g.txn_depth += 1
        try:
            yield db
        finally:
            g.txn_depth -= 1
        return
    db.execute("BEGIN IMMEDIATE")
    g.txn_depth = 1
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    else:
        db.execute("COMMIT")
    finally:
        g.txn_depth = 0


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def migration_files(directory=None):
    """Numbered migration scripts in apply order, as [(version, path), ...]."""
    directory = Path(directory) if directory else MIGRATIONS_DIR
    found = []
    for path in directory.glob("*.sql"):
        match = _MIGRATION_NAME.match(path.name)
        if match:
            found.append((int(match.group(1)), path))
    numbers = [version for version, _ in found]
    if len(set(numbers)) != len(numbers):
        raise RuntimeError(f"duplicate migration number under {directory}")
    return sorted(found)


def latest_version(directory=None):
    """Version a database built from the current schema.sql sits at. 0 is the
    baseline: schema.sql as of the day migrations were introduced."""
    files = migration_files(directory)
    return files[-1][0] if files else 0


def schema_version(db=None):
    """The database's own recorded version (SQLite's PRAGMA user_version)."""
    return (db or get_db()).execute("PRAGMA user_version").fetchone()[0]


def apply_migrations(db=None, directory=None):
    """Apply every migration numbered above the database's user_version.

    Each script runs in its own BEGIN IMMEDIATE ... COMMIT *together with* its
    stamp, so a failure rolls the change back and leaves the version untouched
    — the run is resumable and re-running is a no-op. Scripts execute verbatim:
    unlike schema.sql they are never passed through str.format, so a literal
    brace in a migration can never be mistaken for a template slot, and an old
    migration's SQL stays frozen as written even as spec.py moves on.

    Returns the versions applied, oldest first.
    """
    db = db or get_db()
    current = schema_version(db)
    applied = []
    for version, path in migration_files(directory):
        if version <= current:
            continue
        # executescript() commits any open transaction before it runs, so the
        # transaction control lives inside the script rather than in
        # transaction(). Migration files must not open one of their own.
        try:
            db.executescript(f"BEGIN IMMEDIATE;\n{path.read_text()}\n"
                             f"PRAGMA user_version = {int(version)};\nCOMMIT;")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        applied.append(version)
    return applied


def _ensure_migrated(db):
    path = current_app.config["DATABASE"]
    if path in _migrated:
        return
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                  " LIMIT 1").fetchone() is None:
        return  # empty file: init_db() is about to create and stamp the schema
    apply_migrations(db)
    _migrated.add(path)


def init_db():
    schema = (Path(__file__).parent / "schema.sql").read_text().format(**SCHEMA_SUBS)
    db = get_db()
    db.executescript(schema)
    # schema.sql already carries every migration's effect, so a fresh database
    # is stamped at the latest version, never replayed through the set.
    db.execute(f"PRAGMA user_version = {int(latest_version())}")
    _migrated.add(current_app.config["DATABASE"])


def query(sql, args=()):
    return get_db().execute(sql, args).fetchall()


def one(sql, args=()):
    return get_db().execute(sql, args).fetchone()


def execute(sql, args=()):
    """Run a write. Commits immediately unless inside transaction()."""
    return get_db().execute(sql, args).lastrowid


def insert(table, fields, audit_action="create", application_id=None, summary=None):
    """Insert a row (adding timestamps) and audit it. Returns the new id.

    The row and its audit entry commit together: they are a pair — a record
    the trail has no memory of creating is not a state this database should
    be able to reach — and one commit costs one fsync where two cost two. A
    caller already inside transaction() simply joins it.
    """
    fields = dict(fields)
    fields.setdefault("created_at", now())
    if table != "audit_log":
        fields.setdefault("updated_at", now())
    cols = ",".join(fields)
    marks = ",".join("?" for _ in fields)
    with transaction():
        rowid = execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})",  # noqa: S608
                        tuple(fields.values()))
        if audit_action:
            audit(audit_action, table, rowid, application_id=application_id,
                  summary=summary or f"{table} #{rowid} created")
    return rowid


def _fmt(value, cap=60):
    """Render a field value for an audit summary, truncated to cap chars."""
    text = "NULL" if value is None else str(value)
    return text[: cap - 1] + "…" if len(text) > cap else text


def update_row(table, rowid, fields, application_id=None, summary=None,
               audit_action="update", old=None):
    """Update a row and audit it; the two commit together (see insert()).

    `old` lets a caller hand over the row it already holds instead of making
    this re-read it. When every field already holds the value being written,
    the UPDATE and its `updated_at` bump are skipped — the row did not change,
    so its "last changed" clock must not move — but the audit entry is still
    written: that an operator saved this record is a fact the trail keeps
    whether or not anything moved, and dropping it is not the same saving as
    dropping the write. Only a caller with an `old` row can no-op, so the
    unaudited catalog writes are untouched, and the comparison is Python's,
    which errs toward writing: "5" and 5 differ (a harmless UPDATE runs), and
    what it calls equal SQLite's column affinity would store identically.
    """
    fields = dict(fields)
    if old is None and audit_action == "update":
        old = one(f"SELECT * FROM {table} WHERE id=?", (rowid,))  # noqa: S608
    changed = [k for k, v in fields.items() if old is None or old[k] != v]
    with transaction():
        if changed:
            fields["updated_at"] = now()
            sets = ",".join(f"{k}=?" for k in fields)
            execute(f"UPDATE {table} SET {sets} WHERE id=?",  # noqa: S608
                    (*fields.values(), rowid))
        if audit_action:
            summary = summary or f"{table} #{rowid} updated"
            changes = "; ".join(f"{k}: {_fmt(old[k])} -> {_fmt(fields[k])}"
                                for k in changed if k != "updated_at") \
                if old is not None else ""
            if changes:
                summary = f"{summary} [{changes}]"
            audit(audit_action, table, rowid, application_id=application_id,
                  summary=summary)


def backup_dir():
    """Where backups land: `instance/backups/`, beside the database itself.

    Chosen because `system/instance/` is already in .gitignore — a backup holds
    every grantee record in the database, so the one thing it must never do is
    become committable. Anywhere else in the tree would need a new ignore rule
    that a later `git add -f` could still defeat. Owner-only, like instance/.
    """
    path = Path(current_app.instance_path) / "backups"
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def backup_name():
    """First free auto name: `<db stem>-20260721T143012Z[-N].sqlite3`.

    now() with the colons stripped — the same UTC instant every other stored
    timestamp uses, minus the two characters that make a name awkward in a
    shell and invalid on Windows. Lexical order is chronological order.

    The stamp is only second-resolution, so two backups in the same second
    collide; the -N suffix keeps both. Picking a free name rather than failing
    or overwriting is deliberate: an automatic name is the command's own
    choice, so a collision is its problem to solve, and running `make backup`
    twice must neither error nor destroy the first copy.
    """
    directory = backup_dir()
    stem = Path(current_app.config["DATABASE"]).stem
    stamp = now().replace(":", "")
    path = directory / f"{stem}-{stamp}.sqlite3"
    attempt = 1
    while path.exists():
        attempt += 1
        path = directory / f"{stem}-{stamp}-{attempt}.sqlite3"
    return path


def backup(destination=None):
    """Copy the live database to a single self-contained file. Returns the path.

    Uses sqlite3's online backup API rather than a file copy, which get_db()'s
    `journal_mode = WAL` makes unsafe: under WAL a commit lands in the `-wal`
    sidecar and may not be in the main file yet, so `cp` of the database alone
    can silently drop the most recent commits and copying the set unlocked can
    tear them. backup() instead reads through the WAL under a read transaction:
    with pages=-1 the whole database is copied in a single step that cannot
    interleave with a writer, so the result holds every committed row and no
    uncommitted one, and needs no sidecar of its own to be complete.

    Never overwrites: destroying an existing backup is the one failure a backup
    command must not have. An explicit destination raises rather than replace a
    file the operator named — silently writing somewhere else would be worse
    than an error — while an automatic name simply steps to the next free one.
    """
    if destination is None:
        destination = backup_name()
    else:
        destination = Path(destination)
        if destination.exists():
            raise FileExistsError(destination)
    try:
        target = sqlite3.connect(destination)
        try:
            get_db().backup(target, pages=-1)
        finally:
            target.close()
    except BaseException:
        # Never leave a partial file behind looking like a usable backup.
        destination.unlink(missing_ok=True)
        raise
    destination.chmod(0o600)
    # Audited after the copy, so the entry records a backup that demonstrably
    # happened. The consequence is that a backup never contains its own row —
    # the live database is where you look to see that it was taken.
    audit("export", "database",
          summary=f"database backed up to {destination.name} via CLI")
    return destination


def audit(action, entity_type, entity_id=None, application_id=None, summary=""):
    actor_id = g.user["id"] if getattr(g, "user", None) else None
    execute(
        "INSERT INTO audit_log (actor_id, action, entity_type, entity_id,"
        " application_id, summary, created_at) VALUES (?,?,?,?,?,?,?)",
        (actor_id, action, entity_type, entity_id, application_id, summary, now()),
    )
