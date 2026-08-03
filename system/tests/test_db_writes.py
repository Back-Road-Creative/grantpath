"""db.py's write path: an entity and its audit entry commit together, and an
update that changes nothing skips the write without losing the trail."""

from datetime import datetime, timedelta, timezone

import pytest

from app import db as database

GHOST = {"client_name": "Ghost Org", "client_code": "GHOST",
         "primary_contact_name": "G", "primary_contact_email": "g@example.test"}
OLD_STAMP = "2000-01-01T00:00:00Z"


def _river():
    """RIVER's row, its updated_at first set stale so any write to it shows."""
    rowid = database.one("SELECT id FROM clients WHERE client_code='RIVER'")["id"]
    database.execute("UPDATE clients SET updated_at=? WHERE id=?", (OLD_STAMP, rowid))
    return database.one("SELECT * FROM clients WHERE id=?", (rowid,))


def _stamp_and_summary(rowid):
    return (database.one("SELECT updated_at FROM clients WHERE id=?", (rowid,))[0],
            database.one("SELECT summary FROM audit_log WHERE entity_type='clients'"
                         " AND entity_id=? ORDER BY id DESC", (rowid,)))


def _boom(*args, **kwargs):
    raise RuntimeError("audit write failed")


def test_insert_rolls_back_the_row_when_its_audit_write_fails(app, monkeypatch):
    with app.app_context():
        monkeypatch.setattr(database, "audit", _boom)
        with pytest.raises(RuntimeError):
            database.insert("clients", dict(GHOST))
        assert database.one("SELECT id FROM clients WHERE client_code='GHOST'") is None


def test_insert_joins_the_callers_open_transaction(app):
    """Nesting still works: the caller's block is the unit that rolls back."""
    with app.app_context():
        with pytest.raises(RuntimeError), database.transaction():
            database.insert("clients", dict(GHOST), summary="ghost created")
            raise RuntimeError("caller aborted")
        assert database.one("SELECT id FROM clients WHERE client_code='GHOST'") is None
        assert database.one("SELECT id FROM audit_log WHERE summary='ghost created'") \
            is None


def test_no_op_update_skips_the_write_but_still_records_the_action(app):
    with app.app_context():
        row = _river()
        database.update_row("clients", row["id"], {"city": row["city"]})
        stamp, entry = _stamp_and_summary(row["id"])
        assert stamp == OLD_STAMP           # no write, so no updated_at bump
        assert entry is not None            # the operator's save is on record
        assert "[" not in entry["summary"]  # ...claiming nothing changed


def test_a_real_change_writes_and_diffs_against_a_preloaded_row(app):
    with app.app_context():
        row = _river()
        database.update_row("clients", row["id"], {"city": "Elsewhere"}, old=row)
        stamp, entry = _stamp_and_summary(row["id"])
        assert stamp != OLD_STAMP
        assert "city: Riverbend -> Elsewhere" in entry["summary"]


def test_a_value_of_another_type_is_never_mistaken_for_a_no_op(app):
    """"5" and 5 are not the same value here, so the write must still happen."""
    with app.app_context():
        row = _river()
        database.execute("UPDATE clients SET ntee_code='5' WHERE id=?", (row["id"],))
        database.update_row("clients", row["id"], {"ntee_code": 5})
        assert _stamp_and_summary(row["id"])[0] != OLD_STAMP


def test_now_offset_shifts_the_stamp_and_the_default_is_unchanged(app):
    """offset_seconds stamps the past in the one stored format; the default (0)
    reproduces the bare now() so existing callers see no change."""
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    with app.app_context():
        floor = datetime.now(timezone.utc).replace(microsecond=0)
        default = datetime.strptime(database.now(), fmt).replace(tzinfo=timezone.utc)
        past = datetime.strptime(
            database.now(offset_seconds=-90), fmt).replace(tzinfo=timezone.utc)
    # Same format both ways (strptime would raise otherwise). Default unchanged:
    # it stamps the current second, within a beat of the floor captured above.
    assert floor <= default <= floor + timedelta(seconds=5)
    # A negative offset lands ~90s earlier, still in that format.
    assert 89 <= (default - past).total_seconds() <= 91
