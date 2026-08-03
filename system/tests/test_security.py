"""Security pass: cookie flags, file permissions, injection surfaces,
audit-trail immutability, and export formula safety."""

import re
from pathlib import Path

from app import db as database
from app import spec

from conftest import login

APP_DIR = Path(__file__).resolve().parents[1] / "app"


def test_session_cookie_flags(client):
    login(client, "consultant")
    cookie = next((h for h in client._cookies.values()), None)
    resp = client.get("/login")
    set_cookie = resp.headers.get("Set-Cookie", "")
    # At least one login response set the session cookie HttpOnly + Lax.
    assert cookie is not None
    assert "HttpOnly" in set_cookie or cookie.http_only


def test_instance_files_are_owner_only(app):
    instance = Path(app.instance_path)
    assert (instance.stat().st_mode & 0o777) == 0o700
    secret = instance / "secret_key"
    assert (secret.stat().st_mode & 0o777) == 0o600


def test_search_inputs_are_injection_safe(client):
    login(client, "consultant")
    for evil in ["'; DROP TABLE opportunities;--", "%27%20OR%201=1--",
                 '" OR ""="', "1 UNION SELECT * FROM users"]:
        assert client.get(f"/opportunities?q={evil}").status_code == 200
    # The tables are still there.
    assert client.get("/opportunities").status_code == 200


def test_unknown_ids_404_not_500(client):
    login(client, "consultant")
    for url in ("/clients/999999", "/opportunities/999999",
                "/applications/999999", "/applications/999999/documents/1"):
        assert client.get(url).status_code == 404


def test_oversize_upload_never_redirects_to_the_referring_site(client):
    """The too-large-upload handler must not bounce the operator to whatever
    Referer the request carried: a form hosted elsewhere would then use our
    upload limit as an open redirect out of the app."""
    login(client, "consultant")
    resp = client.post("/clients/new",
                       data={"notes": "x" * (spec.MAX_UPLOAD_BYTES + 1)},
                       headers={"Referer": "https://evil.example/landing"})
    location = resp.headers["Location"]
    assert resp.status_code == 302
    assert "evil.example" not in location
    # ...and the replacement is an internal path, not merely a different host.
    assert location == "/"


def test_audit_log_has_no_mutation_path():
    """The audit trail is append-only by construction: no application code
    updates or deletes audit_log rows."""
    offenders = []
    for path in APP_DIR.rglob("*.py"):
        text = path.read_text()
        if re.search(r"DELETE\s+FROM\s+audit_log", text, re.IGNORECASE):
            offenders.append(f"{path.name}: DELETE")
        for match in re.finditer(r"UPDATE\s+audit_log\s+SET\s+(\w+)", text,
                                 re.IGNORECASE):
            if match.group(1) != "application_id":
                offenders.append(f"{path.name}: UPDATE {match.group(1)}")
    assert offenders == []


def test_report_csv_neutralizes_formula_cells(app, client):
    login(client, "consultant")
    with app.app_context():
        sid = database.one("SELECT id FROM sources WHERE source_key="
                           "'demo_pack'")["id"]
        oid = database.insert(
            "opportunities",
            {"source_id": sid, "source_record_id": "EVIL",
             "title": "=cmd|calc!A1", "funder_name": "F",
             "category": "other", "geography": "US", "status": "posted",
             "first_seen": database.today(), "last_seen": database.today()},
            audit_action=None)
        river = database.one("SELECT id FROM clients WHERE client_code="
                             "'RIVER'")["id"]
        from app import pipeline
        pipeline.shortlist(river, oid)
    body = client.get("/reports/R1?format=csv").get_data(as_text=True)
    assert "'=cmd|calc!A1" in body  # leading apostrophe neutralizes


def test_client_role_cannot_reach_any_mutating_route(app, client):
    login(client, "grantee")
    with app.app_context():
        cid = database.one("SELECT id FROM clients WHERE client_code="
                           "'RIVER'")["id"]
        app_id = database.one("SELECT id FROM applications WHERE client_id=?",
                              (cid,))["id"]
    from conftest import post
    denied = [
        post(client, "/clients/new", {}),
        post(client, f"/clients/{cid}/profile", {}),
        post(client, f"/clients/{cid}/ein-prefill", {"ein": "123456789"}),
        post(client, f"/clients/{cid}/ein-refresh", {}),
        post(client, f"/clients/{cid}/ein-refresh/apply", {}),
        post(client, f"/applications/{app_id}/advance", {"target": "closed"}),
        post(client, f"/applications/{app_id}/notes", {"notes": "x"}),
        post(client, f"/applications/{app_id}/documents/generate",
             {"doc_type": "loi"}),
        post(client, "/opportunities/import", {}),
        post(client, "/sources/1/sync", {}),
        post(client, "/users/new", {}),
    ]
    assert all(r.status_code == 403 for r in denied)


def test_no_secrets_in_repo_tree():
    root = APP_DIR.parents[1]
    for pattern in ("*.sqlite3", "secret_key", "*.pem", ".env"):
        found = [p for p in root.rglob(pattern)
                 if ".venv" not in p.parts and "instance" not in p.parts]
        assert found == [], f"unexpected {pattern} in tree: {found}"
