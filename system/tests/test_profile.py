"""Grantee profile: options-first editing, completeness meter, EIN prefill
(recorded fixture; the lookup itself is an explicit online action)."""

import json
from pathlib import Path

from app import db as database
from app import profiles, propublica

from conftest import client_id, get_csrf, login

PP_ORG = json.loads((Path(__file__).parent / "fixtures" /
                     "propublica_org.json").read_text())


def test_profile_save_and_meter(app, client):
    login(client, "consultant")
    cid = client_id(app, "CEDAR")
    page = client.get(f"/clients/{cid}").get_data(as_text=True)
    assert "Profile completeness: <strong>0/6</strong>" in page
    client.post(f"/clients/{cid}/profile", data={
        "csrf_token": get_csrf(client), "org_type": "nonprofit_other",
        "state": "IA", "city": "Cedar Falls", "capacity_band": "under_25k",
        "mission": "Youth programs.", "focus_areas": ["education"],
        "geographies": ["IA"], "certifications": ["sam_uei"], "ein": "",
        "annual_revenue": "", "ntee_code": ""})
    page = client.get(f"/clients/{cid}").get_data(as_text=True)
    assert "Profile completeness: <strong>6/6</strong>" in page
    with app.app_context():
        rows = database.query("SELECT focus_area FROM client_focus_areas"
                              " WHERE client_id=?", (cid,))
        assert [r["focus_area"] for r in rows] == ["education"]


def test_load_sorts_each_option_list_and_takes_a_preloaded_row(app):
    """One query feeds three lists, so each value must land in its own list,
    still sorted — and handing load() the clients row must change nothing."""
    with app.app_context():
        row = database.one("SELECT * FROM clients WHERE client_code='RIVER'")
        profile = profiles.load(row["id"], row)
        assert profile == profiles.load(row["id"])
        assert profile["focus_areas"] == ["food_nutrition", "social_services"]
        assert profile["geographies"] == ["OH"]
        assert profile["certifications"] == ["sam_uei"]
        assert profiles.load(999999) is None


def test_profile_rejects_bad_options(app, client):
    login(client, "consultant")
    cid = client_id(app, "CEDAR")
    client.post(f"/clients/{cid}/profile", data={
        "csrf_token": get_csrf(client), "org_type": "megacorp",
        "focus_areas": ["nonsense"], "geographies": ["XX"],
        "ein": "", "city": "", "state": "", "capacity_band": "",
        "annual_revenue": "", "ntee_code": "", "mission": ""})
    with app.app_context():
        row = database.one("SELECT org_type FROM clients WHERE id=?", (cid,))
        assert row["org_type"] is None  # invalid select rejected
        assert database.query("SELECT * FROM client_focus_areas WHERE"
                              " client_id=?", (cid,)) == []


def test_ein_normalization():
    assert propublica.normalize_ein("00-0000001") == "000000001"
    assert propublica.normalize_ein("12345") is None


def test_ein_prefill_from_fixture(app, client, monkeypatch):
    monkeypatch.setattr(propublica, "http_fetch", lambda path: PP_ORG)
    login(client, "consultant")
    cid = client_id(app, "CEDAR")
    page = client.post(f"/clients/{cid}/ein-prefill", data={
        "csrf_token": get_csrf(client), "ein": "00-0000001"},
        follow_redirects=True).get_data(as_text=True)
    assert "Prefilled from the EIN registry" in page
    # Identity fields land in the form; the registered client name is never
    # overwritten by a registry lookup.
    assert 'value="Example City"' in page
    assert 'value="000000001"' in page
    with app.app_context():  # nothing saved until the form is submitted
        row = database.one("SELECT ein FROM clients WHERE id=?", (cid,))
        assert row["ein"] is None


def test_ein_prefill_offline_falls_back(app, client, monkeypatch):
    def boom(path):
        raise OSError("no network")
    monkeypatch.setattr(propublica, "http_fetch", boom)
    login(client, "consultant")
    cid = client_id(app, "CEDAR")
    page = client.post(f"/clients/{cid}/ein-prefill", data={
        "csrf_token": get_csrf(client), "ein": "000000001"},
        follow_redirects=True).get_data(as_text=True)
    assert "fill the profile manually" in page


def test_capacity_from_revenue_bands():
    assert propublica.capacity_from_revenue(10_000) == "under_25k"
    assert propublica.capacity_from_revenue(320_000) == "k100_500k"
    assert propublica.capacity_from_revenue(5_000_000) == "over_1m"
    assert propublica.capacity_from_revenue(None) is None


def _set_ein(app, cid, ein="00-0000001", ntee_code=None):
    with app.app_context():
        database.execute("UPDATE clients SET ein=?, ntee_code=? WHERE id=?",
                         (propublica.normalize_ein(ein), ntee_code, cid))


def test_refresh_diffs_stored_against_registry(app, client, monkeypatch):
    """Re-prefill shows stored vs upstream and writes nothing on its own."""
    monkeypatch.setattr(propublica, "http_fetch", lambda path: PP_ORG)
    login(client, "consultant")
    cid = client_id(app, "RIVER")
    _set_ein(app, cid, ntee_code="K30")
    page = client.post(f"/clients/{cid}/ein-refresh",
                       data={"csrf_token": get_csrf(client)},
                       follow_redirects=True).get_data(as_text=True)
    assert "Registry refresh" in page and "Riverbend" in page  # stored city
    assert "Example City" in page                              # upstream city
    # The curated mission is never offered for replacement, and an upstream
    # blank (this fixture has no NTEE code) never proposes erasing a value.
    assert "Mission Statement" not in page and "NTEE" not in page
    with app.app_context():  # confirm screen only — no write yet
        row = database.one("SELECT city, ntee_code FROM clients WHERE id=?",
                           (cid,))
        assert row["city"] == "Riverbend" and row["ntee_code"] == "K30"


def test_refresh_applies_only_ticked_fields(app, client, monkeypatch):
    monkeypatch.setattr(propublica, "http_fetch", lambda path: PP_ORG)
    login(client, "consultant")
    cid = client_id(app, "RIVER")
    _set_ein(app, cid)
    client.post(f"/clients/{cid}/ein-refresh/apply", data={
        "csrf_token": get_csrf(client), "apply": ["city"],
        "new_city": "Example City", "new_state": "OR"})
    with app.app_context():
        row = database.one("SELECT city, state, mission FROM clients WHERE"
                           " id=?", (cid,))
        assert row["city"] == "Example City"   # ticked -> applied
        assert row["state"] == "OH"            # unticked -> untouched
        assert row["mission"].startswith("Regional food security")
        audit = database.one("SELECT summary FROM audit_log WHERE"
                             " entity_type='clients' ORDER BY id DESC")
        assert "EIN registry refresh applied" in audit["summary"]
        assert "city: Riverbend -> Example City" in audit["summary"]


def test_refresh_offline_leaves_profile_alone(app, client, monkeypatch):
    def boom(path):
        raise OSError("no network")
    monkeypatch.setattr(propublica, "http_fetch", boom)
    login(client, "consultant")
    cid = client_id(app, "RIVER")
    _set_ein(app, cid)
    page = client.post(f"/clients/{cid}/ein-refresh",
                       data={"csrf_token": get_csrf(client)},
                       follow_redirects=True).get_data(as_text=True)
    assert "the stored profile is unchanged" in page


def test_bulk_scan_is_paced_and_survives_one_failure(app):
    """One bad EIN must not abort the pass; calls are paced, not hammered."""
    calls, pauses = [], []

    def fetcher(path):
        calls.append(path)
        if "111111111" in path:
            raise OSError("no network")
        return PP_ORG

    with app.app_context():
        database.execute("UPDATE clients SET ein='000000001' WHERE"
                         " client_code='RIVER'")
        database.execute("UPDATE clients SET ein='111111111' WHERE"
                         " client_code='CEDAR'")
        rows = database.query("SELECT * FROM clients WHERE ein IS NOT NULL"
                              " ORDER BY client_code")
        results = list(propublica.scan_clients(rows, fetcher=fetcher,
                                               sleep=pauses.append))
    codes = {row["client_code"]: (drift, error) for row, drift, error in results}
    assert len(calls) == 2 and pauses == [propublica.REQUEST_PAUSE]
    assert codes["CEDAR"] == ([], "lookup failed: OSError")  # reported, not raised
    river = {field: new for field, _, new in codes["RIVER"][0]}
    assert river["city"] == "Example City"           # ...and the scan continued


def test_bulk_scan_cli_reports_without_writing(app, monkeypatch):
    # One EIN client -> one call, no sleep: the suite stays fast and offline.
    monkeypatch.setattr(propublica, "http_fetch", lambda path: PP_ORG)
    with app.app_context():
        database.execute("UPDATE clients SET ein='000000001' WHERE"
                         " client_code='RIVER'")
    out = app.test_cli_runner().invoke(args=["clients", "refresh-profiles"])
    assert "RIVER: " in out.output and "No profile was changed" in out.output
    with app.app_context():
        row = database.one("SELECT city FROM clients WHERE client_code="
                           "'RIVER'")
        assert row["city"] == "Riverbend"


def test_option_drift_respects_gap_and_curated_rules():
    """Only join tables with a reliable upstream (focus areas from NTEE,
    geography from the org's state) are considered; a blank upstream or an
    already-held value is never offered; empty lists fill by default (ticked),
    curated lists add deliberately (unticked)."""
    empty = {"focus_areas": [], "geographies": [], "certifications": []}
    drift = {k: (v, c) for k, v, c in profiles.option_drift(
        empty, {"state": "OR", "focus_area": "food_nutrition"})}
    assert drift == {"geographies": ("OR", True),
                     "focus_areas": ("food_nutrition", True)}
    curated = {"focus_areas": ["food_nutrition"], "geographies": ["OH"],
               "certifications": ["sam_uei"]}
    # focus upstream blank -> no diff; OR not held -> offered unticked;
    # certifications never even iterated (no upstream source).
    assert profiles.option_drift(curated, {"state": "OR", "focus_area": ""}) \
        == [("geographies", "OR", False)]
    # A value the profile already holds is not re-offered.
    assert profiles.option_drift(curated, {"state": "OH"}) == []


def test_parse_option_adds_rejects_forged_or_invalid_options():
    """Untrusted checkboxes: only a real option source + a valid value survives,
    so certifications and unknown codes can never be injected."""
    assert profiles.parse_option_adds([
        "opt:geographies:OR",             # valid
        "opt:focus_areas:food_nutrition",  # valid
        "city",                           # scalar field name -> ignored
        "opt:geographies:XX",             # not a real geography -> dropped
        "opt:certifications:sam_uei",     # no such option source -> dropped
        "opt:bogus:whatever",             # unknown key -> dropped
    ]) == {"geographies": ["OR"], "focus_areas": ["food_nutrition"]}


def test_refresh_offers_and_adds_upstream_option(app, client, monkeypatch):
    """The org's registry state is offered as a geography to add — unticked,
    because the list is already curated — and written only once ticked."""
    monkeypatch.setattr(propublica, "http_fetch", lambda path: PP_ORG)
    login(client, "consultant")
    cid = client_id(app, "RIVER")
    _set_ein(app, cid)
    page = client.post(f"/clients/{cid}/ein-refresh",
                       data={"csrf_token": get_csrf(client)},
                       follow_redirects=True).get_data(as_text=True)
    assert "Geography served" in page
    assert 'value="opt:geographies:OR"' in page
    assert 'value="opt:geographies:OR" checked' not in page  # unticked default
    with app.app_context():  # confirm screen writes nothing
        geos = database.query("SELECT geography FROM client_geographies WHERE"
                              " client_id=? ORDER BY geography", (cid,))
        assert [g["geography"] for g in geos] == ["OH"]
    client.post(f"/clients/{cid}/ein-refresh/apply", data={
        "csrf_token": get_csrf(client), "apply": ["opt:geographies:OR"]})
    with app.app_context():  # ticked -> unioned onto the stored list
        geos = database.query("SELECT geography FROM client_geographies WHERE"
                              " client_id=? ORDER BY geography", (cid,))
        assert [g["geography"] for g in geos] == ["OH", "OR"]


def test_refresh_blank_upstream_option_is_no_diff(app, client, monkeypatch):
    """The fixture carries no NTEE code, so no focus area is derivable — a blank
    upstream never proposes a focus-area addition."""
    monkeypatch.setattr(propublica, "http_fetch", lambda path: PP_ORG)
    login(client, "consultant")
    cid = client_id(app, "RIVER")
    _set_ein(app, cid)
    page = client.post(f"/clients/{cid}/ein-refresh",
                       data={"csrf_token": get_csrf(client)},
                       follow_redirects=True).get_data(as_text=True)
    assert "opt:focus_areas" not in page and "Focus area" not in page


def test_refresh_never_touches_certifications(app, client, monkeypatch):
    """Certifications have no reliable registry source: never offered on the
    confirm screen, and a forged certification checkbox is ignored."""
    monkeypatch.setattr(propublica, "http_fetch", lambda path: PP_ORG)
    login(client, "consultant")
    cid = client_id(app, "RIVER")
    _set_ein(app, cid)
    page = client.post(f"/clients/{cid}/ein-refresh",
                       data={"csrf_token": get_csrf(client)},
                       follow_redirects=True).get_data(as_text=True)
    assert "opt:certifications" not in page
    client.post(f"/clients/{cid}/ein-refresh/apply", data={
        "csrf_token": get_csrf(client),
        "apply": ["opt:certifications:single_audit"]})
    with app.app_context():
        certs = database.query("SELECT certification FROM client_certifications"
                               " WHERE client_id=? ORDER BY certification", (cid,))
        assert [c["certification"] for c in certs] == ["sam_uei"]  # unchanged


def test_refresh_scalar_apply_leaves_untouched_options_alone(app, client,
                                                             monkeypatch):
    """A ticked scalar field never drags an un-ticked option add along —
    each change needs its own tick."""
    monkeypatch.setattr(propublica, "http_fetch", lambda path: PP_ORG)
    login(client, "consultant")
    cid = client_id(app, "RIVER")
    _set_ein(app, cid)
    client.post(f"/clients/{cid}/ein-refresh/apply", data={
        "csrf_token": get_csrf(client), "apply": ["city"],
        "new_city": "Example City"})
    with app.app_context():
        row = database.one("SELECT city FROM clients WHERE id=?", (cid,))
        geos = database.query("SELECT geography FROM client_geographies WHERE"
                              " client_id=? ORDER BY geography", (cid,))
        assert row["city"] == "Example City"            # ticked scalar applied
        assert [g["geography"] for g in geos] == ["OH"]  # option not auto-added


def test_grantee_cannot_edit_profile(app, client):
    login(client, "grantee")
    cid = client_id(app, "RIVER")
    assert client.get(f"/clients/{cid}/profile").status_code == 403
