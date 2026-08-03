"""Authentication and session behavior."""

from app import db as database

from conftest import get_csrf, login, post


def test_login_page_renders(client):
    page = client.get("/login").get_data(as_text=True)
    assert "GrantPath" in page and "csrf_token" in page


def test_login_logout_roundtrip(client):
    page = login(client, "consultant").get_data(as_text=True)
    assert "Dashboard" in page
    page = post(client, "/logout", {}, follow_redirects=True).get_data(as_text=True)
    assert "Sign in" in page


def test_bad_password_rejected(client):
    token = get_csrf(client)
    page = client.post("/login", data={"username": "consultant",
                                       "password": "wrong",
                                       "csrf_token": token},
                       follow_redirects=True).get_data(as_text=True)
    assert "Invalid username or password." in page


def test_unauthenticated_redirects_to_login(client):
    resp = client.get("/")
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]


def test_post_without_csrf_rejected(client):
    login(client, "consultant")
    resp = client.post("/logout", data={})
    assert resp.status_code == 400


def test_login_lockout_after_failures(client):
    for _ in range(5):
        token = get_csrf(client)
        client.post("/login", data={"username": "consultant",
                                    "password": "wrong", "csrf_token": token})
    token = get_csrf(client)
    page = client.post("/login", data={"username": "consultant",
                                       "password": "wrong", "csrf_token": token},
                       follow_redirects=True).get_data(as_text=True)
    assert "Too many failed attempts" in page


def test_passwords_stored_as_scrypt(app):
    with app.app_context():
        for row in database.query("SELECT password_hash FROM users"):
            assert row["password_hash"].startswith("scrypt$")


def test_logins_are_audited(app, client):
    login(client, "admin")
    with app.app_context():
        row = database.one("SELECT * FROM audit_log WHERE action='login'"
                           " ORDER BY id DESC")
        assert row is not None and "admin logged in" in row["summary"]
