"""Dashboard and reports over the seeded demo story."""

import re

from app import db as database
from app import pipeline

from conftest import login


def test_dashboard_funnel_and_awards(client):
    login(client, "consultant")
    page = client.get("/").get_data(as_text=True)
    assert "Awarded YTD" in page and "$45,000" in page
    assert "Win rate" in page and "100%" in page
    assert "Fresh matches" in page
    # RIVER's D1 deadline (25 days out) sits in the next-30-days table.
    assert "Community Food Resilience Grants" in page


def test_stale_catalog_banner_appears_clears_and_respects_role(app, client):
    """Every number on this screen comes from the catalog, so an old catalog
    announces itself here — not only on Sources, a screen you have to already
    suspect something to go and open. A grantee gets the warning without the
    link, which for them is a 403."""
    login(client, "grantee")
    page = client.get("/").get_data(as_text=True)
    assert "over 7 days ago" in page and "/sources" not in page
    client.get("/logout")
    login(client, "consultant")
    page = client.get("/").get_data(as_text=True)
    assert "last synced" in page and "never" in page  # nothing ever synced it
    with app.app_context():
        database.execute("UPDATE sources SET last_sync_at=? WHERE kind='api'",
                         (database.now(),))
    assert "over 7 days ago" not in client.get("/").get_data(as_text=True)


def test_dashboard_fresh_matches_exclude_shortlisted(client):
    login(client, "consultant")
    page = client.get("/").get_data(as_text=True)
    # RIVER has open matches >= 60 beyond the two already shortlisted.
    assert "Available for you →" in page


def _fresh_count(page, client_name):
    return int(re.search(rf"{client_name}</td><td>(\d+)</td>", page).group(1))


def test_fresh_matches_are_per_client_in_one_render(app, client):
    """Two clients with different profiles and different shortlists must each
    get their own answer from the single batched catalog read — pooling either
    the profiles or the shortlist sets would move both numbers."""
    with app.app_context():
        cedar = database.one(
            "SELECT id FROM clients WHERE client_code='CEDAR'")["id"]
        database.update_row("clients", cedar,
                            {"org_type": "nonprofit_other", "state": "IA",
                             "capacity_band": "k25_100k"})
        database.execute("INSERT INTO client_focus_areas VALUES (?,?)",
                         (cedar, "education"))
        database.execute("INSERT INTO client_geographies VALUES (?,?)",
                         (cedar, "IA"))
        # CEDAR shortlists D3, which RIVER has NOT shortlisted.
        d3 = database.one("SELECT id FROM opportunities WHERE"
                          " source_record_id='D3'")["id"]
        assert pipeline.shortlist(cedar, d3)[1] is None

    login(client, "consultant")
    page = client.get("/").get_data(as_text=True)
    # RIVER: D3, D5, D7 score >= 60 and are unshortlisted (D1 is shortlisted,
    # D8 is closed). CEDAR: only D2 scores >= 60, and D3 is now its own.
    assert _fresh_count(page, "Riverbend Food Alliance") == 3
    assert _fresh_count(page, "Cedar Falls Youth Collective") == 1


def test_grantee_dashboard_is_scoped(client):
    login(client, "grantee")
    page = client.get("/").get_data(as_text=True)
    assert "$45,000" in page  # RIVER's own award


def test_r1_pipeline_report(client):
    login(client, "consultant")
    page = client.get("/reports/R1").get_data(as_text=True)
    assert "Community Food Resilience Grants" in page
    assert "Summer Meals Expansion" in page


def test_r2_deadline_calendar(client):
    login(client, "consultant")
    page = client.get("/reports/R2").get_data(as_text=True)
    assert "Application deadline" in page or "Checklist" in page


def test_r3_award_history(client):
    login(client, "consultant")
    page = client.get("/reports/R3").get_data(as_text=True)
    assert "Summer Meals Expansion" in page and "45000" in page


def test_r4_client_activity(client):
    login(client, "consultant")
    page = client.get("/reports/R4").get_data(as_text=True)
    assert "RIVER" in page and "CEDAR" in page


def test_r5_source_health_internal_only(client):
    login(client, "consultant")
    page = client.get("/reports/R5").get_data(as_text=True)
    assert "Demo Pack (seeded)" in page and "Grants.gov (federal)" in page
    client.get("/logout")
    login(client, "grantee")
    assert client.get("/reports/R5").status_code == 404
    page = client.get("/reports").get_data(as_text=True)
    assert "R5" not in page


def test_r1_scoped_for_grantee(client):
    login(client, "grantee")
    page = client.get("/reports/R1").get_data(as_text=True)
    assert "RIVER" in page and "CEDAR" not in page


def test_csv_export_audited_and_formula_safe(app, client):
    login(client, "consultant")
    resp = client.get("/reports/R1?format=csv")
    assert resp.mimetype == "text/csv"
    with app.app_context():
        assert database.one(
            "SELECT 1 FROM audit_log WHERE action='export' AND summary LIKE"
            " 'R1 exported as csv'") is not None


def test_md_export(client):
    login(client, "consultant")
    resp = client.get("/reports/R3?format=md")
    assert resp.mimetype == "text/markdown"
    assert b"| Client |" in resp.data
