"""Catalog schema v1: spec-substituted CHECKs and the FTS index triggers."""

import sqlite3

import pytest

from app import db as database


def _add_source(key="test_api"):
    return database.insert(
        "sources", {"source_key": key, "source_name": "Test Source",
                    "kind": "api"}, audit_action=None)


def _add_opp(source_id, **over):
    fields = {"source_id": source_id, "source_record_id": over.pop("rid", "1"),
              "title": "Youth Food Security Program",
              "funder_name": "Dept. of Agriculture",
              "synopsis": "Support for regional food access projects.",
              "category": "food_nutrition", "geography": "US",
              "status": "posted", "first_seen": database.today(),
              "last_seen": database.today()}
    fields.update(over)
    return database.insert("opportunities", fields, audit_action=None)


def _fts(term):
    return database.query(
        "SELECT rowid FROM opportunities_fts WHERE opportunities_fts MATCH ?",
        (term,))


def test_enum_checks_enforced(app):
    with app.app_context():
        sid = _add_source()
        for field, bad in [("status", "open"), ("category", "youth"),
                           ("geography", "ZZ")]:
            with pytest.raises(sqlite3.IntegrityError):
                _add_opp(sid, rid=f"bad-{field}", **{field: bad})


def test_upsert_key_is_source_scoped(app):
    with app.app_context():
        a, b = _add_source("test_api"), _add_source("state_csv")
        _add_opp(a, rid="X-1")
        _add_opp(b, rid="X-1")  # same record id, different source: fine
        with pytest.raises(sqlite3.IntegrityError):
            _add_opp(a, rid="X-1")  # duplicate within one source: rejected


def test_org_type_join_checked(app):
    with app.app_context():
        oid = _add_opp(_add_source())
        database.execute("INSERT INTO opportunity_org_types VALUES (?,?)",
                         (oid, "nonprofit_501c3"))
        with pytest.raises(sqlite3.IntegrityError):
            database.execute("INSERT INTO opportunity_org_types VALUES (?,?)",
                             (oid, "megacorp"))


def test_fts_follows_insert_update_delete(app):
    with app.app_context():
        oid = _add_opp(_add_source(), title="Zephyrgrant Wind Initiative",
                       synopsis="Quorvax turbine support.")
        assert [r["rowid"] for r in _fts('"zephyrgrant"')] == [oid]
        database.execute("UPDATE opportunities SET title='Bramblewood Fund',"
                         " synopsis='Hedges', funder_name='DOT' WHERE id=?",
                         (oid,))
        assert _fts('"zephyrgrant"') == []
        assert [r["rowid"] for r in _fts('"bramblewood"')] == [oid]
        database.execute("DELETE FROM opportunities WHERE id=?", (oid,))
        assert _fts('"bramblewood"') == []


def test_fts_update_trigger_is_scoped_to_indexed_columns(app):
    # The declaration itself, so a later widening back to a bare AFTER UPDATE
    # is caught even if no behavioural test happens to notice.
    with app.app_context():
        sql = database.one("SELECT sql FROM sqlite_master WHERE type='trigger'"
                           " AND name='opportunities_fts_au'")["sql"]
        assert "AFTER UPDATE OF title, synopsis, funder_name" in sql


def test_last_seen_bump_does_not_touch_the_fts_index(app):
    """A sync's last_seen bump must not re-tokenize the row.

    total_changes counts the FTS shadow-table writes the trigger makes, so it
    separates "fired and rewrote identical text" from "did not fire" — which
    a MATCH assertion cannot, both leaving the same searchable result.
    """
    with app.app_context():
        oid = _add_opp(_add_source(), title="Zephyrgrant Wind Initiative",
                       synopsis="Quorvax turbine support.")
        db = database.get_db()
        before = db.total_changes
        database.execute("UPDATE opportunities SET last_seen=?, updated_at=?"
                         " WHERE id=?", ("2026-01-02", "2026-01-02", oid))
        # Exactly one row written: the opportunities row itself. Under the old
        # unqualified trigger this was 5 — a delete and a re-insert of the
        # unchanged title, synopsis and funder_name on top of it.
        assert db.total_changes - before == 1
        # And the index is still correct, so no rebuild is owed.
        assert [r["rowid"] for r in _fts('"zephyrgrant"')] == [oid]


def test_fts_follows_a_single_indexed_column_edit(app):
    """The regression risk in narrowing: a column left off the trigger's list
    goes stale in the index silently, with nothing raising."""
    with app.app_context():
        sid = _add_source()
        for rid, column, value, term in [
                ("t", "title", "Bramblewood Fund", '"bramblewood"'),
                ("s", "synopsis", "Hedgerow maintenance", '"hedgerow"'),
                ("f", "funder_name", "Dept. of Thistle", '"thistle"')]:
            oid = _add_opp(sid, rid=rid, title=f"Zephyrgrant {rid}",
                           synopsis=f"Quorvax {rid}",
                           funder_name=f"Dept. of Numbat {rid}")
            database.execute(
                f"UPDATE opportunities SET {column}=? WHERE id=?",  # noqa: S608
                (value, oid))  # column name comes from the literal list above
            assert [r["rowid"] for r in _fts(term)] == [oid], column
            # The superseded text is gone too, not merely shadowed by the new.
            stale = {"title": '"zephyrgrant"', "synopsis": '"quorvax"',
                     "funder_name": '"numbat"'}[column]
            assert oid not in [r["rowid"] for r in _fts(stale)], column
        # Delete-then-insert bookkeeping stayed consistent across all three.
        assert database.query("INSERT INTO opportunities_fts(opportunities_fts)"
                              " VALUES('integrity-check')") == []
