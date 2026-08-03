"""Report row builders: the R4/R5 aggregate rewrites, the Python 90-day
horizon and the shared CSV helper must all be invisible — same rows, same CSV
bytes, same header. The old per-client / per-source loops are reproduced
verbatim below and pinned against the new ones on the same database, including
what aggregation quietly gets wrong: a client with no applications and a source
with neither opportunities nor sync runs."""

import csv
import io
from datetime import date, timedelta

from app import csvout
from app import db as database
from app import spec
from app.blueprints import reports

from conftest import login


def old_csv_safe(row):
    """The pre-extraction neutralizer, character for character."""
    return ["'" + cell if isinstance(cell, str)
            and cell.startswith(("=", "+", "-", "@")) else cell for cell in row]


def old_rows_r4():
    """R4 before: one client query, then three queries per client."""
    year_start = database.today()[:4] + "-01-01"
    out = []
    for c in database.query("SELECT c.* FROM clients c WHERE 1=1"
                            " ORDER BY c.client_code"):
        counts = {r["stage"]: r["n"] for r in database.query(
            "SELECT stage, COUNT(*) n FROM applications WHERE client_id=?"
            " GROUP BY stage", (c["id"],))}
        ytd = database.one(
            "SELECT COALESCE(SUM(award_amount), 0) total FROM applications"
            " WHERE client_id=? AND award_date >= ?",
            (c["id"], year_start))["total"]
        last = database.one(
            "SELECT MAX(updated_at) stamp FROM applications WHERE client_id=?",
            (c["id"],))["stamp"]
        out.append([c["client_code"], sum(counts.values()),
                    counts.get("shortlisted", 0), counts.get("preparing", 0),
                    counts.get("submitted", 0),
                    counts.get("awarded", 0) + counts.get("closed", 0),
                    ytd, last])
    return out


def old_rows_r5():
    """R5 before: one source query, then two queries per source."""
    out = []
    for s in database.query("SELECT * FROM sources ORDER BY source_name"):
        n = database.one("SELECT COUNT(*) n FROM opportunities WHERE"
                         " source_id=?", (s["id"],))["n"]
        run = database.one("SELECT * FROM sync_runs WHERE source_id=?"
                           " ORDER BY id DESC LIMIT 1", (s["id"],))
        out.append([s["source_name"], s["kind"], n, s["last_sync_at"],
                    run["status"] if run else None,
                    run["added"] if run else None,
                    run["updated"] if run else None,
                    run["closed"] if run else None,
                    run["quarantined"] if run else None,
                    run["message"] if run else None])
    return out


def widen(app):
    """A client that has never applied, a source nothing ever synced, and two
    runs on one source so only the newer may show."""
    with app.app_context():
        database.insert("clients", {
            "client_name": "Zephyr Arts Guild", "client_code": "ZED",
            "primary_contact_name": "Z",
            "primary_contact_email": "z@zephyr.example"}, audit_action=None)
        database.insert("sources", {
            "source_key": "quiet", "source_name": "Aaa Quiet Feed",
            "kind": "csv"}, audit_action=None)
        demo = database.one("SELECT id FROM sources WHERE"
                            " source_key='demo_pack'")["id"]
        for status, added, message in [("failed", 1, "older run"),
                                       ("ok", 4, "=cmd|calc!A1")]:
            database.insert("sync_runs", {
                "source_id": demo, "started_at": database.now(),
                "status": status, "added": added, "updated": 2, "closed": 1,
                "quarantined": 0, "message": message}, audit_action=None)
        # Pin the award in the current year: a real YTD sum on any run date.
        database.execute("UPDATE applications SET award_date=? WHERE"
                         " award_amount IS NOT NULL", (database.today(),))


def test_r4_aggregate_matches_the_per_client_loop(app):
    widen(app)
    with app.app_context():
        expected, actual = old_rows_r4(), reports.rows_r4()
    assert actual == expected
    codes = [r[0] for r in actual]
    assert codes == sorted(codes) and codes == ["CEDAR", "RIVER", "ZED"]
    # Never applied: still listed, zeroes not NULLs, integer-0 YTD as before.
    zed = next(r for r in actual if r[0] == "ZED")
    assert zed == ["ZED", 0, 0, 0, 0, 0, 0, None]
    assert all(isinstance(v, int) for v in zed[1:7])
    river = next(r for r in actual if r[0] == "RIVER")
    assert river[1] == sum(river[2:6]) == 2
    assert river[6] == 45000.0 and river[7] is not None


def test_r5_grouped_counts_match_the_per_source_loop(app):
    widen(app)
    with app.app_context():
        expected, actual = old_rows_r5(), reports.rows_r5()
    assert actual == expected
    names = [r[0] for r in actual]
    assert names == sorted(names) and len(names) == 3
    # A source with no opportunities and no sync run: 0, then an all-None tail.
    assert next(r for r in actual if r[0] == "Aaa Quiet Feed") == [
        "Aaa Quiet Feed", "csv", 0, None, None, None, None, None, None, None]
    assert next(r for r in actual if r[0] == "Grants.gov (federal)")[2] == 0
    # The populated source: 8 demo opportunities and only its newest run.
    demo = next(r for r in actual if r[0] == "Demo Pack (seeded)")
    assert (demo[2], demo[4], demo[5], demo[9]) == (8, "ok", 4, "=cmd|calc!A1")


def test_r4_and_r5_no_longer_scale_their_query_count(app, monkeypatch):
    widen(app)
    calls = []

    def spy(real):
        return lambda sql, args=(): (calls.append(sql), real(sql, args))[1]

    monkeypatch.setattr(database, "query", spy(database.query))
    monkeypatch.setattr(database, "one", spy(database.one))
    counts = []
    with app.app_context():
        for build in (old_rows_r4, reports.rows_r4, old_rows_r5,
                      reports.rows_r5):
            calls.clear()
            build()
            counts.append(len(calls))
    # 3 clients and 3 sources: 1+3N and 1+2N collapse to a flat 1 and 2.
    assert counts == [1 + 3 * 3, 1, 1 + 2 * 3, 2]


def test_r2_horizon_matches_sqlite_date_arithmetic(app):
    with app.app_context():
        today = database.today()
        horizon = database.query("SELECT date(?, '+90 days')", (today,))[0][0]
    assert (date.fromisoformat(today) + timedelta(days=90)).isoformat() == horizon


def test_every_report_csv_is_byte_identical_through_the_shared_helper(app,
                                                                     client):
    """Body and Content-Disposition for R1-R5, rebuilt the way reports.py did
    before the helper was extracted."""
    widen(app)
    login(client, "consultant")
    stamp = database.today().replace("-", "")
    bodies = {}
    for report_id, report in spec.REPORTS.items():
        with app.app_context():
            rows = reports.ROW_BUILDERS[report_id]()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(report["columns"])
        writer.writerows(old_csv_safe(row) for row in rows)
        resp = client.get(f"/reports/{report_id}?format=csv")
        bodies[report_id] = resp.get_data(as_text=True)
        assert bodies[report_id] == buf.getvalue(), report_id
        assert resp.headers["Content-Disposition"] == (
            f"attachment; filename={report_id.lower()}-{stamp}.csv")
    # R5's newest sync-run note is a formula cell, so the shared neutralizer
    # really ran on an exported report body.
    assert "'=cmd|calc!A1" in bodies["R5"]


def test_shared_csv_safe_matches_the_extracted_original(app):
    cells = ["=cmd|calc!A1", "+1", "-1", "@x", "ok", 5, None]
    assert csvout.csv_safe(cells) == old_csv_safe(cells)
    assert csvout.csv_safe(cells)[:4] == ["'=cmd|calc!A1", "'+1", "'-1", "'@x"]
    with app.app_context():
        header = csvout.download("a\r\n", "audit-log").headers
    stamp = database.today().replace("-", "")
    assert header["Content-Disposition"] == \
        f"attachment; filename=audit-log-{stamp}.csv"
