"""Client registration and editing."""

from app import db as database

from conftest import login, post


def test_register_client(app, client):
    login(client, "consultant")
    resp = post(client, "/clients/new", {
        "client_name": "Harbor Youth Services", "client_code": "HYS",
        "primary_contact_name": "Ana Reyes",
        "primary_contact_email": "ana@hys.example"}, follow_redirects=True)
    page = resp.get_data(as_text=True)
    assert "Client registered." in page and "Harbor Youth Services" in page
    with app.app_context():
        row = database.one("SELECT * FROM clients WHERE client_code='HYS'")
        assert row["client_name"] == "Harbor Youth Services"
        audit = database.one("SELECT * FROM audit_log WHERE entity_type='clients'"
                             " AND summary LIKE '%HYS%' ORDER BY id DESC")
        assert audit is not None


def test_duplicate_client_code_rejected(client):
    login(client, "consultant")
    page = post(client, "/clients/new", {
        "client_name": "Duplicate Org", "client_code": "RIVER",
        "primary_contact_name": "X", "primary_contact_email": "x@x.example"},
        follow_redirects=True).get_data(as_text=True)
    assert "Client Code is already in use." in page


def test_invalid_code_format_rejected(client):
    login(client, "consultant")
    page = post(client, "/clients/new", {
        "client_name": "Bad Code Org", "client_code": "bad code",
        "primary_contact_name": "X", "primary_contact_email": "x@x.example"},
        follow_redirects=True).get_data(as_text=True)
    assert "does not match the required format" in page


def test_edit_client_keeps_code(app, client):
    login(client, "consultant")
    from conftest import client_id
    cid = client_id(app, "RIVER")
    post(client, f"/clients/{cid}/edit", {
        "client_name": "Riverbend Food Alliance",
        "primary_contact_name": "Ruth Ellis",
        "primary_contact_email": "ruth@riverbend.example",
        "phone": "555-0100"}, follow_redirects=True)
    with app.app_context():
        row = database.one("SELECT * FROM clients WHERE id=?", (cid,))
        assert row["phone"] == "555-0100" and row["client_code"] == "RIVER"


def test_unknown_form_field_rejected(client):
    login(client, "consultant")
    page = post(client, "/clients/new", {
        "client_name": "Sneaky Org", "client_code": "SNK",
        "primary_contact_name": "X", "primary_contact_email": "x@x.example",
        "evil_field": "1"}, follow_redirects=True).get_data(as_text=True)
    assert "Unknown field." in page
