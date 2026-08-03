"""CSV opportunity connector: spec validation, dry-run, atomicity, upsert."""

import io
from datetime import date, timedelta

from app import db as database

from conftest import client_id, get_csrf, login, post

HEADER = ("source_record_id,title,funder_name,synopsis,category,geography,"
          "org_types,amount_floor,amount_ceiling,open_date,close_date,"
          "status,raw_url")
GOOD_ROW = ("OH-24-001,Ohio Youth Food Access,Ohio DNR,Local food programs,"
            "food_nutrition,OH,nonprofit_501c3;government_local,"
            "5000,25000,2026-07-01,2026-09-15,posted,https://ohio.example/1")


def _import(client, body, commit=True, new_source="Ohio pack", source_id=None):
    data = {"csrf_token": get_csrf(client),
            "csv_file": (io.BytesIO(body.encode()), "opps.csv")}
    if new_source:
        data["new_source_name"] = new_source
    if source_id:
        data["source_id"] = str(source_id)
    if commit:
        data["commit"] = "on"
    return client.post("/opportunities/import", data=data,
                       content_type="multipart/form-data",
                       follow_redirects=True)


def _commit_stash(client):
    """Click the one-click 'Commit this dry run' button."""
    return client.post("/opportunities/import",
                       data={"csrf_token": get_csrf(client),
                             "commit_stash": "1"}, follow_redirects=True)


def _pack_count(source_key="csv_ohio_pack"):
    return database.one(
        "SELECT COUNT(*) n FROM opportunities o JOIN sources s ON"
        " s.id=o.source_id WHERE s.source_key=?", (source_key,))["n"]


def _counts():
    return {t: database.one(f"SELECT COUNT(*) n FROM {t}")["n"]  # noqa: S608
            for t in ("sources", "opportunities", "audit_log")}


def _source_exists(source_key="csv_ohio_pack"):
    return database.one("SELECT 1 FROM sources WHERE source_key=?",
                        (source_key,)) is not None


def test_commit_lands_row_and_source(app, client):
    login(client, "consultant")
    page = _import(client, f"{HEADER}\n{GOOD_ROW}").get_data(as_text=True)
    assert "1 added" in page
    with app.app_context():
        row = database.one("SELECT o.*, s.source_key FROM opportunities o"
                           " JOIN sources s ON s.id=o.source_id"
                           " WHERE s.source_key='csv_ohio_pack'")
        assert row["title"] == "Ohio Youth Food Access"
        assert row["geography"] == "OH" and row["source_key"] == "csv_ohio_pack"
        types = [r["org_type"] for r in database.query(
            "SELECT org_type FROM opportunity_org_types WHERE opportunity_id=?"
            " ORDER BY org_type", (row["id"],))]
        assert types == ["government_local", "nonprofit_501c3"]


def test_dry_run_creates_nothing(app, client):
    login(client, "consultant")
    page = _import(client, f"{HEADER}\n{GOOD_ROW}",
                   commit=False).get_data(as_text=True)
    assert "Dry run: 1 row(s) valid" in page
    with app.app_context():
        assert _pack_count() == 0


def test_one_bad_row_blocks_whole_file(app, client):
    login(client, "consultant")
    bad = GOOD_ROW.replace("OH-24-001", "OH-24-002").replace(
        "food_nutrition", "not_a_category")
    page = _import(client,
                   f"{HEADER}\n{GOOD_ROW}\n{bad}").get_data(as_text=True)
    assert "Nothing imported" in page
    with app.app_context():
        assert _pack_count() == 0
        assert not _source_exists()  # the named source is part of the file


def test_formula_cell_rejected(client):
    login(client, "consultant")
    evil = GOOD_ROW.replace("Ohio Youth Food Access", "=cmd()")
    page = _import(client, f"{HEADER}\n{evil}").get_data(as_text=True)
    assert "formula character" in page


def test_duplicate_record_id_in_file_rejected(client):
    login(client, "consultant")
    page = _import(client,
                   f"{HEADER}\n{GOOD_ROW}\n{GOOD_ROW}").get_data(as_text=True)
    assert "Duplicate Record ID" in page


def test_reimport_updates_in_place(app, client):
    login(client, "consultant")
    _import(client, f"{HEADER}\n{GOOD_ROW}")
    with app.app_context():
        sid = database.one("SELECT id FROM sources WHERE source_key="
                           "'csv_ohio_pack'")["id"]
    updated = GOOD_ROW.replace("25000", "40000")
    page = _import(client, f"{HEADER}\n{updated}", new_source=None,
                   source_id=sid).get_data(as_text=True)
    assert "1 updated" in page
    with app.app_context():
        assert _pack_count() == 1
        assert database.one(
            "SELECT o.amount_ceiling FROM opportunities o JOIN sources s ON"
            " s.id=o.source_id WHERE s.source_key='csv_ohio_pack'")[0] == 40000


def test_reimport_moved_deadline_reconciles_checklist(app, client):
    """A re-import that moves a close_date must re-derive the checklist due
    dates that hang off it — the reconciliation the sync path already runs.

    Red before the fix: _commit_report called upsert_opportunity with the
    default shifts=None and never reconciled, so a shortlisted client's
    'Submit the application' item stayed pinned to the *old* deadline — shown
    due two months out after the funder pulled it into ten days."""
    login(client, "consultant")
    today = date.today()
    far = (today + timedelta(days=60)).isoformat()
    near = (today + timedelta(days=10)).isoformat()
    far_row = GOOD_ROW.replace("2026-09-15", far)
    near_row = GOOD_ROW.replace("2026-09-15", near)

    _import(client, f"{HEADER}\n{far_row}")
    with app.app_context():
        opp = database.one("SELECT o.id, o.source_id FROM opportunities o JOIN"
                           " sources s ON s.id=o.source_id"
                           " WHERE s.source_key='csv_ohio_pack'")
        oid, sid = opp["id"], opp["source_id"]
        cid = client_id(app, "RIVER")
    # Shortlist builds the checklist off the far deadline; 'Submit the
    # application' has days_before=0, so its due date is the deadline itself.
    post(client, f"/clients/{cid}/shortlist/{oid}", {}, follow_redirects=True)
    read = ("SELECT due_date FROM checklist_items WHERE application_id=? AND"
            " title='Submit the application'")
    with app.app_context():
        app_id = database.one(
            "SELECT id FROM applications ORDER BY id DESC")["id"]
        assert database.one(read, (app_id,))["due_date"] == far
    # Re-import the same record with the deadline pulled in -> reconciled.
    page = _import(client, f"{HEADER}\n{near_row}", new_source=None,
                   source_id=sid).get_data(as_text=True)
    assert "1 updated" in page
    with app.app_context():
        assert database.one(read, (app_id,))["due_date"] == near


def test_dry_run_changes_nothing_at_all(app, client):
    """A dry run is read-only. Registering the source it named was a write —
    the database must come out exactly as it went in, clean file or not."""
    login(client, "consultant")
    with app.app_context():
        before = _counts()
    _import(client, f"{HEADER}\n{GOOD_ROW}", commit=False)
    bad = GOOD_ROW.replace("food_nutrition", "not_a_category")
    page = _import(client, f"{HEADER}\n{bad}",
                   commit=False).get_data(as_text=True)
    assert "Commit this dry run" not in page  # a failed file offers no commit
    with app.app_context():
        assert _counts() == before and not _source_exists()


def test_stashed_dry_run_commits_with_one_click(app, client):
    login(client, "consultant")
    page = _import(client, f"{HEADER}\n{GOOD_ROW}",
                   commit=False).get_data(as_text=True)
    assert "Commit this dry run" in page
    page = _commit_stash(client).get_data(as_text=True)
    assert "1 added" in page
    with app.app_context():
        assert _pack_count() == 1 and _source_exists()
    # Single use: the stash is spent, so a second click cannot double-import.
    page = _commit_stash(client).get_data(as_text=True)
    assert "no longer available" in page
    with app.app_context():
        assert _pack_count() == 1


def test_stash_is_invisible_to_another_session(app, client):
    """The token lives only in the signed session cookie: a second operator
    cannot see — let alone commit — someone else's pending dry run."""
    login(client, "consultant")
    _import(client, f"{HEADER}\n{GOOD_ROW}", commit=False)
    other = app.test_client()
    login(other, "admin")
    assert "Commit this dry run" not in other.get(
        "/opportunities/import").get_data(as_text=True)
    assert "no longer available" in _commit_stash(other).get_data(as_text=True)
    with app.app_context():
        assert _pack_count() == 0


def _csv_file(tmp_path, body):
    path = tmp_path / "pack.csv"
    path.write_text(f"{HEADER}\n{body}\n")
    return str(path)


def test_cli_dry_runs_then_commits(app, tmp_path):
    args = ["opportunities", "import-csv", "demo_pack",
            _csv_file(tmp_path, GOOD_ROW)]
    runner = app.test_cli_runner()
    with app.app_context():
        before = _pack_count("demo_pack")
    assert "Dry run: 1 row(s) valid" in runner.invoke(args=args).output
    with app.app_context():
        assert _pack_count("demo_pack") == before
    assert "1 added" in runner.invoke(args=[*args, "--commit"]).output
    with app.app_context():
        assert _pack_count("demo_pack") == before + 1


def test_cli_refuses_bad_rows_and_unknown_sources(app, tmp_path):
    path = _csv_file(tmp_path, GOOD_ROW.replace("food_nutrition", "nope"))
    runner = app.test_cli_runner()
    bad = runner.invoke(args=["opportunities", "import-csv", "demo_pack", path,
                              "--commit"])
    assert bad.exit_code != 0 and "line 2: category" in bad.output
    gone = runner.invoke(args=["opportunities", "import-csv", "csv_nope", path])
    assert gone.exit_code != 0 and "No CSV source" in gone.output
    with app.app_context():
        assert not database.one("SELECT 1 FROM opportunities WHERE"
                                " source_record_id='OH-24-001'")


def test_grantee_cannot_import(client):
    login(client, "grantee")
    assert client.get("/opportunities/import").status_code == 403
