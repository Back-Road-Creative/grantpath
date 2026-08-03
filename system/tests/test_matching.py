"""Fit-score engine: golden scores, determinism, ranking, and the
'Available for you' view."""

from datetime import date, timedelta

from app import db as database
from app import matching

from conftest import client_id, login

FULL_PROFILE = {"org_type": "nonprofit_501c3", "state": "OH",
                "geographies": ["OH"], "focus_areas": ["food_nutrition"],
                "capacity_band": "k25_100k"}


def _opp(**over):
    fields = {"geography": "US", "category": "food_nutrition",
              "amount_floor": 10_000, "amount_ceiling": 60_000,
              "close_date": (date.today() + timedelta(days=45)).isoformat(),
              "id": 1}
    fields.update(over)
    return fields


def test_perfect_state_match_scores_100():
    value, reasons = matching.score(
        FULL_PROFILE, _opp(geography="OH"), {"nonprofit_501c3"})
    assert value == 100
    assert any("OH ✓" in r for r in reasons)


def test_national_scores_slightly_below_state():
    national, _ = matching.score(FULL_PROFILE, _opp(), {"nonprofit_501c3"})
    state, _ = matching.score(FULL_PROFILE, _opp(geography="OH"),
                              {"nonprofit_501c3"})
    assert state > national


def test_ineligible_org_type_scores_zero_on_that_axis():
    full, _ = matching.score(FULL_PROFILE, _opp(), {"nonprofit_501c3"})
    miss, reasons = matching.score(FULL_PROFILE, _opp(), {"tribal"})
    assert full - miss == matching.WEIGHTS["org_type"]
    assert any("✗" in r for r in reasons)


def test_unknown_eligibility_gets_partial_credit():
    unknown, reasons = matching.score(FULL_PROFILE, _opp(), set())
    full, _ = matching.score(FULL_PROFILE, _opp(), {"nonprofit_501c3"})
    assert 0 < full - unknown < matching.WEIGHTS["org_type"]
    assert any("not stated" in r for r in reasons)


def test_deadline_gradient():
    far, _ = matching.score(FULL_PROFILE, _opp(), {"nonprofit_501c3"})
    tight, _ = matching.score(
        FULL_PROFILE,
        _opp(close_date=(date.today() + timedelta(days=10)).isoformat()),
        {"nonprofit_501c3"})
    passed, reasons = matching.score(
        FULL_PROFILE,
        _opp(close_date=(date.today() - timedelta(days=1)).isoformat()),
        {"nonprofit_501c3"})
    assert far > tight > passed
    assert any("passed" in r for r in reasons)


def test_amount_band_mismatch_drops_amount_points():
    fits, _ = matching.score(FULL_PROFILE, _opp(), {"nonprofit_501c3"})
    too_big, _ = matching.score(
        FULL_PROFILE, _opp(amount_floor=2_000_000, amount_ceiling=5_000_000),
        {"nonprofit_501c3"})
    assert fits - too_big == matching.WEIGHTS["amount"]


def test_score_is_deterministic():
    runs = {matching.score(FULL_PROFILE, _opp(geography="OH"),
                           {"nonprofit_501c3"})[0] for _ in range(5)}
    assert runs == {100}


def _seed_two_opps(app):
    with app.app_context():
        sid = database.insert(
            "sources", {"source_key": "pack", "source_name": "Pack",
                        "kind": "csv"}, audit_action=None)

        def add(rid, title, **over):
            types = over.pop("_types", [])
            fields = {"source_id": sid, "source_record_id": rid,
                      "title": title, "funder_name": "F", "category": "other",
                      "geography": "US", "status": "posted",
                      "first_seen": database.today(),
                      "last_seen": database.today()}
            fields.update(over)
            oid = database.insert("opportunities", fields, audit_action=None)
            for t in types:
                database.execute(
                    "INSERT INTO opportunity_org_types VALUES (?,?)", (oid, t))

        add("A", "Ohio Food Grant", category="food_nutrition", geography="OH",
            close_date=(date.today() + timedelta(days=40)).isoformat(),
            amount_floor=10_000, amount_ceiling=50_000,
            _types=["nonprofit_501c3"])
        add("B", "National Bridge Program", category="transportation",
            close_date=(date.today() + timedelta(days=40)).isoformat(),
            _types=["government_local"])


def test_available_for_you_ranks_and_explains(app, client):
    _seed_two_opps(app)
    login(client, "grantee")  # RIVER's seeded profile: OH food nonprofit
    cid = client_id(app, "RIVER")
    page = client.get(f"/clients/{cid}/matches").get_data(as_text=True)
    assert page.index("Ohio Food Grant") < page.index("National Bridge")
    assert "OH ✓" in page and "Food &amp; Nutrition ✓" in page


def test_min_score_filter(app, client):
    _seed_two_opps(app)
    login(client, "consultant")
    cid = client_id(app, "RIVER")
    page = client.get(f"/clients/{cid}/matches?min_score=80").get_data(as_text=True)
    assert "Ohio Food Grant" in page and "National Bridge" not in page


def test_grantee_cannot_see_other_clients_matches(app, client):
    login(client, "grantee")
    other = client_id(app, "CEDAR")
    assert client.get(f"/clients/{other}/matches").status_code == 404


def _seed_deadline_edge_cases(app):
    """An open-status opportunity whose deadline has gone by, and one with no
    deadline posted at all. Both would score for RIVER."""
    with app.app_context():
        sid = database.insert(
            "sources", {"source_key": "edge", "source_name": "Edge",
                        "kind": "csv"}, audit_action=None)
        for rid, title, close, status in [
                ("X", "Expired Food Grant",
                 (date.today() - timedelta(days=1)).isoformat(), "posted"),
                ("Y", "Undated Food Grant", None, "forecasted")]:
            oid = database.insert(
                "opportunities",
                {"source_id": sid, "source_record_id": rid, "title": title,
                 "funder_name": "F", "category": "food_nutrition",
                 "geography": "OH", "status": status, "close_date": close,
                 "amount_floor": 10_000, "amount_ceiling": 50_000,
                 "first_seen": database.today(),
                 "last_seen": database.today()},
                audit_action=None)
            database.execute("INSERT INTO opportunity_org_types VALUES (?,?)",
                             (oid, "nonprofit_501c3"))


def test_past_deadline_dropped_but_undated_kept(app, client):
    """Availability excludes gone-by deadlines; 'no deadline posted' is not
    the same as expired, so a NULL close_date still matches."""
    _seed_deadline_edge_cases(app)
    login(client, "grantee")
    cid = client_id(app, "RIVER")
    page = client.get(f"/clients/{cid}/matches").get_data(as_text=True)
    assert "Expired Food Grant" not in page
    assert "Undated Food Grant" in page
    with app.app_context():
        _, ranked = matching.matches_for_client(cid)
        titles = [m["opp"]["title"] for m in ranked]
        assert "Expired Food Grant" not in titles
        assert "Undated Food Grant" in titles
        assert not any(r == "deadline passed"
                       for m in ranked for r in m["reasons"])


def test_batch_matches_agree_with_per_client(app):
    """The batched read must produce byte-identical results to the per-client
    path — same scores, same reasons, same order, for every client."""
    _seed_two_opps(app)
    with app.app_context():
        ids = [r["id"] for r in database.query(
            "SELECT id FROM clients ORDER BY id")]
        batched = matching.matches_for_clients(ids, min_score=60)
        assert set(batched) == set(ids)
        for cid in ids:
            _, expected = matching.matches_for_client(cid, min_score=60)
            assert [(m["opp"]["id"], m["score"], m["reasons"])
                    for m in batched[cid]] == \
                   [(m["opp"]["id"], m["score"], m["reasons"])
                    for m in expected]
        # Different profiles must not collapse onto one shared answer.
        assert len({tuple(m["opp"]["id"] for m in v)
                    for v in batched.values()}) > 1
