import re
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app import auth
from app import create_app
from app import db as database
from app import seed

# Speed: lower the scrypt work factor for the test run only. The hash format
# records n/r/p, so verification stays self-consistent and the stored-as-scrypt
# assertions still hold.
auth._SCRYPT_N = 2 ** 12

# username -> password, from the seed's demo credential table.
CREDS = {u[0]: u[1] for u in seed.DEMO_USERS}


@pytest.fixture(scope="session")
def db_template(tmp_path_factory):
    """Schema + demo seed, built exactly once; each test copies the file.

    init_db() + seed.run() cost ~0.6s and dominated the suite when every test
    paid it. Building the template needs a real app (seed.run() goes through
    db.get_db(), so any schema/migration work the app does on open is baked
    into the file) — after which the file is made provably self-contained:

    * WAL: get_db() opens `journal_mode = WAL`, so the seed may live partly in
      a `-wal` sidecar. The app context above already closed its connection
      (create_app registers db.close_db as a teardown), and we then checkpoint
      the WAL back into the main file and switch the file to rollback-journal
      mode, which deletes the `-wal`/`-shm` sidecars. `shutil.copyfile` of the
      result is therefore a whole database, never a partial one, with no stale
      sidecar to inherit. Chosen over sqlite3's backup API because the copy
      runs once per test and copyfile is the cheaper of the two; the asserts
      below make the precondition a hard failure rather than a silent one.
    * Isolation: the copy is the only thing shared. Each test gets its own new
      file under its own tmp_path and its own connection, so no test can see
      another test's writes (test_template_copy_is_isolated_* pins this).
    """
    base = tmp_path_factory.mktemp("db-template")
    app = create_app(instance_path=base / "instance",
                     database_path=base / "template.sqlite3")
    with app.app_context():
        database.init_db()
        seed.run()
    template = Path(app.config["DATABASE"])
    con = sqlite3.connect(template)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("PRAGMA journal_mode = DELETE")
    con.close()
    for sidecar in ("-wal", "-shm"):
        assert not template.with_name(template.name + sidecar).exists()
    return template


@pytest.fixture
def app(tmp_path, db_template):
    # Login-throttle state is per-process; clear it so one test's lockout
    # cannot leak into the next test's login.
    auth._failed_logins.clear()
    database_path = tmp_path / "test.sqlite3"
    # Copy before create_app: create_app touch()es the file, which leaves an
    # existing file's contents alone, and chmods the copy to 0600.
    shutil.copyfile(db_template, database_path)
    app = create_app(instance_path=tmp_path / "instance",
                     database_path=database_path)
    app.config.update(TESTING=True)
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def get_csrf(client):
    """The session's current CSRF token, read from the signed session cookie.

    The token is session-bound and both login and logout call session.clear(),
    so it is deliberately *not* cached across requests: session_transaction()
    decodes the cookie the client holds right now, which costs no request
    dispatch and no template render, and cannot go stale. Only when the
    session has no token yet do we fall back to rendering /login so the app's
    own _csrf_token() mints it — the token format stays app-owned.
    """
    with client.session_transaction() as session:
        token = session.get("csrf_token")
    if token:
        return token
    page = client.get("/login").get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', page).group(1)


def login(client, username):
    token = get_csrf(client)
    return client.post("/login", data={"username": username,
                                       "password": CREDS[username],
                                       "csrf_token": token},
                       follow_redirects=True)


def post(client, url, data, **kwargs):
    data = dict(data)
    data["csrf_token"] = get_csrf(client)
    return client.post(url, data=data, **kwargs)


def client_id(app, code):
    with app.app_context():
        return database.one("SELECT id FROM clients WHERE client_code=?",
                            (code,))["id"]
