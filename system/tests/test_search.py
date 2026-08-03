"""Catalog search: FTS, facets, defaults, sort, and injection safety."""

from datetime import date, timedelta

from app import db as database

from conftest import login


def _seed_catalog(app):
    with app.app_context():
        sid = database.insert(
            "sources", {"source_key": "test_pack", "source_name": "Test Pack",
                        "kind": "csv"}, audit_action=None)
        today = date.today()

        def add(rid, title, synopsis, **over):
            fields = {"source_id": sid, "source_record_id": rid,
                      "title": title, "funder_name": over.pop("funder", "Fund"),
                      "synopsis": synopsis, "category": "other",
                      "geography": "US", "status": "posted",
                      "first_seen": database.today(),
                      "last_seen": database.today()}
            fields.update(over)
            oid = database.insert("opportunities", fields, audit_action=None)
            for t in over.get("_types", []):
                database.execute(
                    "INSERT INTO opportunity_org_types VALUES (?,?)", (oid, t))
            return oid

        add("1", "Youth Food Access", "Meals for kids", category="food_nutrition",
            geography="OH", close_date=(today + timedelta(days=20)).isoformat(),
            amount_floor=5_000, amount_ceiling=20_000)
        add("2", "Bridge Engineering Fund", "Roads and bridges",
            category="transportation", close_date=(today + timedelta(days=80)).isoformat(),
            amount_floor=500_000, amount_ceiling=2_000_000)
        add("3", "Arts Residency", "Statewide arts residency", category="arts",
            geography="NY", status="closed")
        add("4", "Tribal Health Initiative", "Community health", category="health")
        # An open (posted) opportunity whose deadline has already passed: the
        # default browse view hides it, an explicit status/all view keeps it.
        add("5", "Expired Water Grant", "Past-deadline water program",
            close_date=(today - timedelta(days=5)).isoformat())
        with app.app_context():
            oid = database.one("SELECT id FROM opportunities WHERE"
                               " source_record_id='4'")["id"]
        database.execute("INSERT INTO opportunity_org_types VALUES (?,?)",
                         (oid, "tribal"))
        return sid


def test_fts_finds_synopsis_terms(app, client):
    _seed_catalog(app)
    login(client, "consultant")
    page = client.get("/opportunities?q=bridges").get_data(as_text=True)
    assert "Bridge Engineering Fund" in page and "Youth Food Access" not in page


def test_default_hides_closed(app, client):
    _seed_catalog(app)
    login(client, "consultant")
    page = client.get("/opportunities").get_data(as_text=True)
    assert "Arts Residency" not in page and "Youth Food Access" in page
    page = client.get("/opportunities?status=closed").get_data(as_text=True)
    assert "Arts Residency" in page and "Youth Food Access" not in page


def test_default_hides_expired_but_keeps_null_deadline(app, client):
    """The default open view drops opportunities whose deadline has passed,
    matching the matches list. A NULL close_date is 'no deadline posted', not
    expired, so it stays. An explicit status pick or 'all' is a deliberate ask
    to see everything, so it still surfaces the expired rows."""
    _seed_catalog(app)
    login(client, "consultant")
    page = client.get("/opportunities").get_data(as_text=True)
    assert "Expired Water Grant" not in page       # past close_date -> hidden
    assert "Tribal Health Initiative" in page       # NULL close_date -> kept
    assert "Youth Food Access" in page              # future close_date -> kept
    # Explicitly asking for a status (the expired row's own 'posted') or 'all'
    # is deliberate — expired rows come back rather than being hidden.
    posted = client.get("/opportunities?status=posted").get_data(as_text=True)
    assert "Expired Water Grant" in posted
    every = client.get("/opportunities?status=all").get_data(as_text=True)
    assert "Expired Water Grant" in every


def test_facets_filter(app, client):
    _seed_catalog(app)
    login(client, "consultant")
    page = client.get("/opportunities?category=food_nutrition").get_data(as_text=True)
    assert "Youth Food Access" in page and "Bridge Engineering" not in page
    page = client.get("/opportunities?org_type=tribal").get_data(as_text=True)
    assert "Tribal Health Initiative" in page and "Youth Food" not in page
    # A state filter also surfaces national (US) opportunities.
    page = client.get("/opportunities?geography=OH").get_data(as_text=True)
    assert "Youth Food Access" in page and "Tribal Health Initiative" in page
    assert "Arts Residency" not in page
    page = client.get("/opportunities?window=30").get_data(as_text=True)
    assert "Youth Food Access" in page and "Bridge Engineering" not in page
    page = client.get("/opportunities?band=over_1m").get_data(as_text=True)
    assert "Bridge Engineering Fund" in page and "Youth Food" not in page


def test_sort_deadline_soonest_nulls_last(app, client):
    _seed_catalog(app)
    login(client, "consultant")
    page = client.get("/opportunities").get_data(as_text=True)
    assert page.index("Youth Food Access") < page.index("Bridge Engineering")
    assert page.index("Bridge Engineering") < page.index("Tribal Health")


def test_fts_injection_safe(app, client):
    _seed_catalog(app)
    login(client, "consultant")
    for evil in ['"food" OR (', 'NEAR(', 'a AND b)', '*', '(((']:
        resp = client.get(f"/opportunities?q={evil}")
        assert resp.status_code == 200


def test_detail_page(app, client):
    _seed_catalog(app)
    login(client, "grantee")  # catalog is public data; all roles browse it
    with app.app_context():
        oid = database.one("SELECT id FROM opportunities WHERE"
                           " source_record_id='1'")["id"]
    page = client.get(f"/opportunities/{oid}").get_data(as_text=True)
    assert "Meals for kids" in page and "Test Pack" in page
