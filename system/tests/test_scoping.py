"""Role gates and client scoping: a Client-Grantee sees only their own org."""

from conftest import client_id, login


def test_grantee_sees_only_own_client(app, client):
    login(client, "grantee")
    page = client.get("/clients").get_data(as_text=True)
    assert "Riverbend Food Alliance" in page
    assert "Cedar Falls Youth Collective" not in page


def test_grantee_cannot_open_other_client(app, client):
    login(client, "grantee")
    other = client_id(app, "CEDAR")
    assert client.get(f"/clients/{other}").status_code == 404


def test_grantee_cannot_reach_admin_screens(client):
    login(client, "grantee")
    assert client.get("/users").status_code == 403
    assert client.get("/audit-log").status_code == 403


def test_grantee_cannot_create_clients(client):
    login(client, "grantee")
    assert client.get("/clients/new").status_code == 403


def test_consultant_sees_whole_portfolio(client):
    login(client, "consultant")
    page = client.get("/clients").get_data(as_text=True)
    assert "Riverbend Food Alliance" in page
    assert "Cedar Falls Youth Collective" in page


def test_consultant_cannot_reach_admin_screens(client):
    login(client, "consultant")
    assert client.get("/users").status_code == 403


def test_grantee_sees_no_internal_only_controls(app, client):
    """The `is_internal` template flag must not widen what a grantee sees."""
    login(client, "grantee")
    for path in ("/", "/clients", f"/clients/{client_id(app, 'RIVER')}"):
        page = client.get(path).get_data(as_text=True)
        for internal_only in (">Sources<", "New Client", "Grantee Profile"):
            assert internal_only not in page, f"{internal_only} leaked on {path}"


def test_scoped_surfaces_never_leak_another_client(client):
    """Every screen that joins clients goes through scope.visible_clients_clause().

    R4 is the sharp end: it LEFT JOINs clients, so it lists a client with no
    applications at all — an unscoped or wrongly-scoped copy of the clause
    shows CEDAR to Riverbend's grantee immediately. The consultant pass is the
    other half: consolidating the clause must not narrow the internal view.
    """
    scoped = ("/", "/applications", "/reports/R1", "/reports/R2",
              "/reports/R3", "/reports/R4")
    login(client, "grantee")
    for path in scoped:
        page = client.get(path).get_data(as_text=True)
        assert "CEDAR" not in page, f"CEDAR leaked to the grantee on {path}"
    assert "RIVER" in client.get("/reports/R4").get_data(as_text=True)
    client.get("/logout")
    login(client, "consultant")
    assert "CEDAR" in client.get("/reports/R4").get_data(as_text=True)


def test_admin_reaches_admin_screens(client):
    login(client, "admin")
    assert client.get("/users").status_code == 200
    assert client.get("/audit-log").status_code == 200
