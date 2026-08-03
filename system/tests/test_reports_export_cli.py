"""`flask reports export-all` and `flask reports digest`.

The export backs one promise — "export everything to CSV and Markdown any
time" — so these pin what makes it trustworthy: every file is written, and a
file on disk is byte-for-byte the Reports-screen download (a second copy of the
report logic would drift). The rest is the safety behaviour: an unscoped export
announces that it is every client's data, a previous export is not silently
overwritten, and the digest is silent and exit-0 on a quiet night.
"""

from app import db as database
from app import pipeline, spec

from conftest import login


def run(app, *args):
    return app.test_cli_runner().invoke(args=["reports", *args])


def add_doc(app, doc_type="loi", body="# LOI\n\nbody"):
    """A generated document on RIVER's first application. Inserted directly so
    two can share an application *and* a type — the case filenames must keep
    apart."""
    with app.app_context():
        app_id = database.one(
            "SELECT a.id FROM applications a JOIN clients c ON c.id=a.client_id"
            " WHERE c.client_code='RIVER' ORDER BY a.id")["id"]
        doc_id = database.insert(
            "generated_documents",
            {"application_id": app_id, "doc_type": doc_type,
             "title": f"{doc_type} doc", "body_md": body}, audit_action=None)
    return app_id, doc_id


def quiet_horizon(app):
    """Push every dated thing out of any digest window: nothing due, nothing
    fresh. Deadlines go far future; `first_seen` goes far past so no open
    opportunity counts as a new match."""
    with app.app_context():
        database.execute("UPDATE checklist_items SET due_date='2099-12-31'")
        database.execute("UPDATE opportunities SET close_date='2099-12-31'")
        database.execute(
            "UPDATE opportunities SET first_seen='2000-01-01T00:00:00Z'")


def test_export_all_writes_everything_and_says_it_is_everything(app, tmp_path):
    app_id, doc_id = add_doc(app)
    _, second = add_doc(app, body="# LOI\n\nregenerated")  # same app + type
    out = run(app, "export-all", str(tmp_path / "out"))
    assert out.exit_code == 0, out.output
    directory = tmp_path / "out"
    for report_id in spec.REPORTS:
        assert (directory / f"{report_id.lower()}.csv").is_file()
        assert (directory / f"{report_id.lower()}.md").is_file()
    # Primary-key suffix: two documents of one type on one application land in
    # two files, neither overwriting the other.
    docs = directory / "documents"
    assert (docs / f"loi-{app_id}-{doc_id}.md").read_text() == "# LOI\n\nbody"
    assert (docs / f"loi-{app_id}-{second}.md").read_text() \
        == "# LOI\n\nregenerated"
    # A full dump is never mistakable for a scoped one: stdout and manifest.
    assert "FULL EXPORT" in out.output and "EVERY client" in out.output
    assert "full data dump (2 clients)" in out.output
    manifest = (directory / "MANIFEST.txt").read_text()
    assert "full data dump" in manifest and "2 generated document(s)" in manifest
    r4 = (directory / "r4.csv").read_text()  # R4 rows every client
    assert "RIVER" in r4 and "CEDAR" in r4
    # An export dropped inside a repository cannot be committed by accident.
    assert (directory / ".gitignore").read_text() == "*\n"
    assert "10 report file(s) and 2 document(s)" in out.output
    with app.app_context():
        assert database.one("SELECT 1 FROM audit_log WHERE action='export' AND"
                            " summary LIKE 'export-all via CLI:%'") is not None


def test_exported_files_are_byte_for_byte_the_web_download(app, client,
                                                           tmp_path):
    """The assertion that keeps the CLI from growing its own copy of the report
    logic: same bytes, every report, same database."""
    assert run(app, "export-all", str(tmp_path / "out")).exit_code == 0
    login(client, "consultant")
    for report_id in spec.REPORTS:
        web = client.get(f"/reports/{report_id}?format=csv").data
        disk = (tmp_path / "out" / f"{report_id.lower()}.csv").read_bytes()
        assert disk == web, report_id
        assert b"\r\n" in disk  # line endings survived the write untranslated
    assert (tmp_path / "out" / "r3.md").read_bytes() \
        == client.get("/reports/R3?format=md").data


def test_a_previous_export_is_never_silently_overwritten(app, tmp_path):
    directory = tmp_path / "out"
    assert run(app, "export-all", str(directory)).exit_code == 0
    (directory / "r1.csv").write_text("operator's copy")
    again = run(app, "export-all", str(directory))
    assert again.exit_code != 0 and "already holds" in again.output
    assert (directory / "r1.csv").read_text() == "operator's copy"
    forced = run(app, "export-all", str(directory), "--force")
    assert forced.exit_code == 0
    assert "Overwriting the previous export" in forced.output
    assert (directory / "r1.csv").read_text() != "operator's copy"


def test_digest_is_silent_on_a_quiet_night_and_speaks_when_due(app):
    quiet_horizon(app)
    # Nothing due is normal operation, not a failure: no output, exit 0.
    assert run(app, "digest").output == ""
    assert run(app, "digest").exit_code == 0
    with app.app_context():
        soon = database.query("SELECT date(?, '+3 days') d",
                              (database.today(),))[0]["d"]
        item = database.one("SELECT id FROM checklist_items WHERE status='open'"
                            " ORDER BY id")["id"]
        database.execute("UPDATE checklist_items SET due_date=? WHERE id=?",
                         (soon, item))
    assert run(app, "digest", "--days", "1").output == ""  # outside the window
    out = run(app, "digest", "--days", "7")
    assert out.exit_code == 0 and soon in out.output
    assert "1 item(s) due in the next 7 days" in out.output


def test_digest_reports_fresh_matches_not_yet_shortlisted(app):
    """The 'what's new' half: open opportunities scoring at least the highlight,
    first seen inside the window and not yet shortlisted, surface per client so
    the operator learns of them without opening the dashboard."""
    # On the fresh seed RIVER has high matches (D3/D5/D7) first seen just now.
    out = run(app, "digest", "--days", "30")
    assert out.exit_code == 0
    assert "new match(es) in the last 30 days" in out.output
    assert "RIVER" in out.output


def test_digest_fresh_matches_respect_the_window_and_shortlisting(app):
    """A match older than the window is not "new"; a shortlisted one is not a
    fresh lead. RIVER appears only through its own fresh D5 — dropping it by
    window or by shortlisting removes RIVER from the section."""
    quiet_horizon(app)  # nothing due, and every match aged out of the window
    assert run(app, "digest", "--days", "30").output == ""
    with app.app_context():
        river = database.one(
            "SELECT id FROM clients WHERE client_code='RIVER'")["id"]
        d5 = database.one("SELECT id FROM opportunities WHERE"
                          " source_record_id='D5'")["id"]
        # First seen 5 days ago: inside a 30-day window, outside a 1-day one.
        database.execute("UPDATE opportunities SET first_seen=? WHERE id=?",
                         (database.now(offset_seconds=-5 * 86400), d5))
    assert "RIVER" in run(app, "digest", "--days", "30").output
    assert run(app, "digest", "--days", "1").output == ""  # older than window
    with app.app_context():
        assert pipeline.shortlist(river, d5)[1] is None  # now a taken lead
    assert "RIVER" not in run(app, "digest", "--days", "30").output


def test_export_all_scoped_to_one_client_matches_that_grantee(app, client,
                                                              tmp_path):
    """--client-code CODE writes that client's own extract: R1-R4 byte-for-byte
    their login's download (no second copy of the report logic), the internal
    R5 dropped, and only their documents — safe to hand a single grantee."""
    app_id, doc_id = add_doc(app)  # a document on RIVER's application
    directory = tmp_path / "river"
    out = run(app, "export-all", str(directory), "--client-code", "RIVER")
    assert out.exit_code == 0, out.output
    assert "CLIENT EXPORT" in out.output and "ONE client — RIVER" in out.output
    assert "8 report file(s) and 1 document(s)" in out.output
    assert not (directory / "r5.csv").exists()  # internal, not a client's data
    login(client, "grantee")  # RIVER's own grantee login
    for report_id in ("R1", "R2", "R3", "R4"):
        web = client.get(f"/reports/{report_id}?format=csv").data
        assert (directory / f"{report_id.lower()}.csv").read_bytes() == web
    # Only RIVER's document, named as the web download names it.
    assert [p.name for p in (directory / "documents").iterdir()] \
        == [f"loi-{app_id}-{doc_id}.md"]
    assert "ONE client — RIVER" in (directory / "MANIFEST.txt").read_text()
    with app.app_context():
        assert database.one("SELECT 1 FROM audit_log WHERE action='export' AND"
                            " summary LIKE '%scope: ONE client — RIVER%'") \
            is not None


def test_client_scope_carries_no_other_clients_data(app, tmp_path):
    """CEDAR has no applications, so scoping to it excludes RIVER entirely:
    an empty documents/ despite a RIVER document, and RIVER absent from R1."""
    add_doc(app)  # RIVER has a document...
    directory = tmp_path / "cedar"
    assert run(app, "export-all", str(directory),
               "--client-code", "CEDAR").exit_code == 0
    assert list((directory / "documents").iterdir()) == []  # ...CEDAR's has none
    assert "RIVER" not in (directory / "r1.csv").read_text()


def test_export_all_rejects_an_unknown_client_code(app, tmp_path):
    directory = tmp_path / "nope"
    out = run(app, "export-all", str(directory), "--client-code", "GHOST")
    assert out.exit_code != 0 and "No client with code" in out.output
    assert not directory.exists()  # validated before the directory is made


def test_export_and_digest_touch_no_network(app, tmp_path, monkeypatch):
    import socket

    def forbidden(*a, **kw):
        raise AssertionError("the export opened a socket")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    assert run(app, "export-all", str(tmp_path / "out")).exit_code == 0
    assert run(app, "digest").exit_code == 0
