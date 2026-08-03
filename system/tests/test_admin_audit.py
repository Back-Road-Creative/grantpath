"""Audit-log screen and its streamed CSV export, plus the catalog's
skip-the-COUNT pagination boundary."""

import csv
import io

from app import db as database
from app import spec
from app.blueprints import opportunities as opps_bp

from conftest import login

# The pre-streaming row query, reproduced verbatim so the streamed export can
# be pinned byte-for-byte against what the buffered implementation produced.
OLD_SQL = ("SELECT a.*, u.display_name actor_name FROM audit_log a LEFT JOIN"
           " users u ON u.id=a.actor_id WHERE 1=1 ORDER BY a.id")


def _buffered_csv(app):
    """The old implementation: fetchall into a StringIO, whole file at once."""
    with app.app_context():
        rows = database.query(OLD_SQL)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["When", "Actor", "Action", "Entity", "Entity ID",
                     "Application ID", "Summary"])
    for r in rows:
        writer.writerow(
            ["'" + c if isinstance(c, str) and c.startswith(("=", "+", "-", "@"))
             else c for c in
             [r["created_at"], r["actor_name"] or "system", r["action"],
              r["entity_type"], r["entity_id"], r["application_id"],
              r["summary"]]])
    return buf.getvalue()


def test_streamed_export_is_byte_identical_to_the_buffered_build(app, client):
    login(client, "admin")
    with app.app_context():
        # An actor-less entry (renders as "system") and a formula cell.
        database.audit("create", "clients", 42, summary="=cmd|calc!A1")
        database.audit("update", "opportunities", 7, summary="plain summary")
    expected = _buffered_csv(app)  # snapshot taken before the export runs
    resp = client.get("/audit-log?format=csv")
    assert resp.mimetype == "text/csv"
    assert resp.headers["Content-Disposition"].startswith("attachment;")
    assert resp.get_data(as_text=True) == expected
    assert "'=cmd|calc!A1" in expected  # the fixture really exercises csv_safe
    with app.app_context():
        entry = database.one(
            "SELECT summary FROM audit_log WHERE action='export' AND"
            " entity_type='audit_log' ORDER BY id DESC")
    # The export's own entry is written before the stream; the id snapshot
    # keeps it out of the file it describes.
    assert entry["summary"].endswith(
        f"({len(expected.splitlines()) - 1} entries)")
    assert entry["summary"] not in expected


def test_filtered_export_streams_only_matching_rows(app, client):
    login(client, "admin")
    with app.app_context():
        database.audit("create", "zz_widgets", 1, summary="only me")
    body = client.get("/audit-log?entity_type=zz_widgets"
                      "&format=csv").get_data(as_text=True)
    assert body.count("\r\n") == 2  # header + the one matching row
    assert "only me" in body and "login" not in body


def test_audit_page_total_counts_every_matching_row(app, client):
    login(client, "admin")
    page = client.get("/audit-log?action=login").get_data(as_text=True)
    with app.app_context():
        total = database.one("SELECT COUNT(*) n FROM audit_log WHERE"
                             " action='login'")["n"]
    assert f"of {total} entries" in page


def test_entity_type_distinct_is_served_by_the_index(app):
    with app.app_context():
        plan = database.query("EXPLAIN QUERY PLAN SELECT DISTINCT entity_type"
                              " FROM audit_log ORDER BY entity_type")
    assert any("idx_audit_entity_type" in r["detail"] for r in plan), \
        [r["detail"] for r in plan]


def _seed_opportunities(app, count):
    """`count` opportunities under their own source, so a source_id filter
    isolates them from the demo seed."""
    with app.app_context(), database.transaction():
        sid = database.insert(
            "sources", {"source_key": "cap_pack", "source_name": "Cap Pack",
                        "kind": "csv"}, audit_action=None)
        for i in range(count):
            database.insert(
                "opportunities",
                {"source_id": sid, "source_record_id": f"CAP{i}",
                 "title": f"Capped {i}", "funder_name": "F",
                 "category": "other", "geography": "US", "status": "posted",
                 "first_seen": database.today(), "last_seen": database.today()},
                audit_action=None)
    return sid


def test_count_is_skipped_only_past_the_row_cap(app, monkeypatch):
    """At or below LIST_MAX_ROWS the row query already knows the total; one
    row past it the COUNT has to run, or "Showing N of M" would lie."""
    cap = spec.LIST_MAX_ROWS
    sid = _seed_opportunities(app, cap + 1)
    args = {"source_id": str(sid), "status": "all"}
    real_one = database.one
    seen = []

    def counting_one(sql, params=()):
        seen.append(sql)
        return real_one(sql, params)

    monkeypatch.setattr(database, "one", counting_one)
    with app.app_context():
        rows, total, _ = opps_bp.search_opportunities(args)
        assert (len(rows), total) == (cap, cap + 1)  # one past the cap
        assert any("COUNT(*)" in sql for sql in seen)

        seen.clear()
        database.execute("DELETE FROM opportunities WHERE source_record_id=?",
                         (f"CAP{cap}",))
        rows, total, _ = opps_bp.search_opportunities(args)
        assert (len(rows), total) == (cap, cap)  # exactly a full page
        assert not any("COUNT(*)" in sql for sql in seen)
