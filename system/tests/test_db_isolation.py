"""The seeded database is built once per session and copied per test. These
two tests, in this order, pin that the copy is a real copy: a write made by
one test must be invisible to the next one, and the seeded rows must still be
there. If the template were ever shared instead of copied, the second test
fails."""

from app import db as database

PROBE = "PROBE"


def test_write_lands_in_this_tests_own_database(app):
    with app.app_context():
        stamp = database.now()
        database.execute(
            "INSERT INTO clients (client_name, client_code,"
            " primary_contact_name, primary_contact_email, created_at,"
            " updated_at) VALUES (?,?,?,?,?,?)",
            ("Isolation Probe", PROBE, "Probe", "probe@example.test",
             stamp, stamp))
        assert database.one("SELECT id FROM clients WHERE client_code=?",
                            (PROBE,)) is not None


def test_previous_tests_write_is_not_visible_here(app):
    with app.app_context():
        assert database.one("SELECT id FROM clients WHERE client_code=?",
                            (PROBE,)) is None
        # ...and this test still got the full seed, not an empty database.
        assert database.one("SELECT id FROM clients WHERE client_code='RIVER'")
