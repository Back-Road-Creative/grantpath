"""Operator CLIs: create-user, reset-password, reseed-demo."""

from app import db as database

from conftest import get_csrf

NEW_USER = ["create-user", "--username", "opsadmin", "--display-name",
            "Ops Admin", "--email", "ops@grantpath.example", "--role", "admin"]


def run(app, args, password=None):
    """Invoke a CLI command, feeding the password prompt over stdin."""
    stdin = f"{password}\n{password}\n" if password is not None else None
    return app.test_cli_runner().invoke(args=args, input=stdin)


def login_as(client, username, password):
    return client.post("/login",
                       data={"username": username, "password": password,
                             "csrf_token": get_csrf(client)},
                       follow_redirects=True).get_data(as_text=True)


def test_create_admin_can_then_log_in(app, client):
    out = run(app, NEW_USER, "ops-password-1")
    assert out.exit_code == 0 and "created" in out.output
    assert "Dashboard" in login_as(client, "opsadmin", "ops-password-1")
    with app.app_context():
        row = database.one("SELECT * FROM users WHERE username='opsadmin'")
        assert row["role"] == "admin" and row["client_id"] is None
        assert row["password_hash"].startswith("scrypt$")


def test_password_is_never_a_command_line_option(app):
    # The strongest guarantee is that no such option exists: a password in argv
    # lands in shell history and in the process table.
    out = run(app, [*NEW_USER, "--password", "ops-password-1"])
    assert out.exit_code != 0 and "no such option" in out.output.lower()
    with app.app_context():
        assert database.one("SELECT id FROM users WHERE username='opsadmin'") is None


def test_role_and_client_binding_is_enforced(app):
    # The users table CHECKs it structurally; the CLI must say so in English.
    args = ["create-user", "--username", "ruthie", "--display-name", "Ruth",
            "--email", "r@riverbend.example", "--role", "client_grantee"]
    out = run(app, args, "ops-password-1")
    assert out.exit_code != 0 and "--client-code" in out.output
    out = run(app, [*NEW_USER, "--client-code", "RIVER"], "ops-password-1")
    assert out.exit_code != 0 and "cannot be linked to a client" in out.output
    assert run(app, [*args, "--client-code", "RIVER"], "ops-password-1").exit_code == 0
    with app.app_context():
        row = database.one("SELECT * FROM users WHERE username='ruthie'")
        assert row["client_id"] == database.one(
            "SELECT id FROM clients WHERE client_code='RIVER'")["id"]


def test_weak_password_and_duplicate_username_are_rejected(app):
    out = run(app, NEW_USER, "short")
    assert out.exit_code != 0 and "at least 8 characters" in out.output
    out = run(app, [*NEW_USER, "--username", "admin"], "ops-password-1")
    assert out.exit_code != 0 and "already in use" in out.output
    with app.app_context():
        assert database.one("SELECT id FROM users WHERE username='opsadmin'") is None


def test_reset_password_replaces_the_hash(app, client):
    with app.app_context():
        before = database.one("SELECT password_hash h FROM users WHERE"
                              " username='consultant'")["h"]
    out = run(app, ["reset-password", "consultant"], "new-password-1")
    assert out.exit_code == 0
    with app.app_context():
        after = database.one("SELECT password_hash h FROM users WHERE"
                             " username='consultant'")["h"]
    assert after != before and after.startswith("scrypt$")
    assert "Invalid username or password." in login_as(
        client, "consultant", "consultant-demo-1")            # old one is dead
    assert "Dashboard" in login_as(client, "consultant", "new-password-1")
    out = run(app, ["reset-password", "nobody"], "new-password-1")
    assert out.exit_code != 0 and "No user named 'nobody'." in out.output
    out = run(app, ["reset-password", "consultant"], "short")
    assert out.exit_code != 0 and "at least 8 characters" in out.output


def test_reseed_demo_redates_without_dropping_rows(app):
    with app.app_context():
        before = database.query(
            "SELECT id, source_record_id FROM opportunities ORDER BY id")
        database.execute("UPDATE opportunities SET close_date='2000-01-01',"
                         " open_date='2000-01-01'")
        # Operator work made during the demo must survive untouched.
        apps_before = [tuple(r) for r in
                       database.query("SELECT id, stage FROM applications")]
    out = run(app, ["reseed-demo"])
    assert out.exit_code == 0 and "Re-dated 8 demo opportunities." in out.output
    with app.app_context():
        after = database.query(
            "SELECT id, source_record_id, close_date FROM opportunities"
            " ORDER BY id")
        assert [(r["id"], r["source_record_id"]) for r in after] == \
               [(r["id"], r["source_record_id"]) for r in before]
        assert all(r["close_date"] != "2000-01-01" for r in after
                   if r["close_date"])
        assert [tuple(r) for r in database.query(
            "SELECT id, stage FROM applications")] == apps_before
        # With no demo pack to identify, the command refuses rather than guess.
        database.execute("UPDATE sources SET source_key='retired' WHERE"
                         " source_key='demo_pack'")
    out = run(app, ["reseed-demo"])
    assert out.exit_code != 0 and "No demo pack in this database" in out.output


def test_every_command_audits_itself_without_a_logged_in_actor(app):
    run(app, NEW_USER, "ops-password-1")
    run(app, ["reset-password", "opsadmin"], "ops-password-2")
    run(app, ["reseed-demo"])
    with app.app_context():
        # GLOB, not LIKE: LIKE is case-insensitive and would match "client".
        rows = database.query("SELECT * FROM audit_log WHERE summary GLOB"
                              " '*via CLI*' ORDER BY id")
    summaries = [r["summary"] for r in rows]
    assert [r["actor_id"] for r in rows] == [None, None, None]  # no g.user
    assert "user 'opsadmin' (Admin) created via CLI" in summaries
    assert "password reset for 'opsadmin' via CLI" in summaries
    assert any(s.startswith("demo pack re-dated via CLI") for s in summaries)
    assert not any("scrypt$" in s for s in summaries)  # no hash material leaks
