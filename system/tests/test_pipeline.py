"""Application pipeline: shortlist -> checklist -> transitions -> award."""

from datetime import date, timedelta

from app import db as database

from conftest import client_id, get_csrf, login, post

DEADLINE_DAYS = 45


def _seed_opp(app, source_key="grants_gov", close_days=DEADLINE_DAYS):
    with app.app_context():
        source = database.one("SELECT id FROM sources WHERE source_key=?",
                              (source_key,))
        sid = source["id"] if source else database.insert(
            "sources", {"source_key": source_key, "source_name": source_key,
                        "kind": "csv"}, audit_action=None)
        oid = database.insert(
            "opportunities",
            {"source_id": sid, "source_record_id": f"T-{close_days}",
             "title": "Food Security Initiative", "funder_name": "USDA",
             "category": "food_nutrition", "geography": "US",
             "status": "posted",
             "close_date": (date.today()
                            + timedelta(days=close_days)).isoformat(),
             "first_seen": database.today(), "last_seen": database.today()},
            audit_action=None)
        database.execute("INSERT INTO opportunity_org_types VALUES (?,?)",
                         (oid, "nonprofit_501c3"))
        return oid


def _shortlist(app, client_http, code="RIVER"):
    cid = client_id(app, code)
    oid = _seed_opp(app)
    resp = post(client_http, f"/clients/{cid}/shortlist/{oid}", {},
                follow_redirects=True)
    with app.app_context():
        row = database.one("SELECT * FROM applications ORDER BY id DESC")
    return cid, oid, row, resp


def test_shortlist_creates_application_and_checklist(app, client):
    login(client, "consultant")
    _, _, application, resp = _shortlist(app, client)
    assert application["stage"] == "shortlisted"
    # RIVER x seeded federal food opp: eligible 30 + national 20 + focus 25
    # + amount-unknown 5 + comfortable deadline 10.
    assert application["fit_score"] == 90
    with app.app_context():
        items = database.query(
            "SELECT * FROM checklist_items WHERE application_id=?"
            " ORDER BY id", (application["id"],))
        titles = [i["title"] for i in items]
        assert "Submit the application" in titles
        assert "Confirm SAM.gov / UEI registration is current" in titles
        sam = next(i for i in items if "SAM.gov" in i["title"])
        assert sam["status"] == "done"  # RIVER's profile carries sam_uei
        submit = next(i for i in items if i["title"] == "Submit the application")
        assert submit["due_date"] == (date.today()
                                      + timedelta(days=DEADLINE_DAYS)).isoformat()


def test_a_moved_deadline_recomputes_open_due_dates(app, client):
    """Due dates are derived from close_date once, at shortlist time, so when the funder pulls the
    deadline in a stale stored date tells the consultant an item is due next week that was due
    yesterday. Recompute is narrow: only rows still open *and* still holding what the generator
    produced from the old close_date move; a ticked-off row is flagged in the UI instead."""
    from app import catalog, pipeline

    login(client, "consultant")
    _, oid, application, _ = _shortlist(app, client)
    app_id = application["id"]
    today = date.today()
    read = "SELECT * FROM checklist_items WHERE application_id=?"
    with app.app_context():
        budget = {i["title"]: i for i in database.query(read, (app_id,))}["Prepare budget"]
        assert budget["due_date"] == (today + timedelta(days=31)).isoformat()
        pipeline.set_checklist_status(budget["id"], "done", {"id": app_id})
        opp = database.one("SELECT * FROM opportunities WHERE id=?", (oid,))
        pulled_in, shifts = (today + timedelta(days=5)).isoformat(), []
        catalog.upsert_opportunity(opp["source_id"], shifts=shifts, fields={
            "source_record_id": opp["source_record_id"], "close_date": pulled_in})
        assert shifts == [(oid, opp["close_date"], pulled_in)]
        # Three still-open generated rows follow; the done one and the auto-done SAM row do not.
        assert pipeline.reconcile_due_dates(shifts) == 3
        after = {i["title"]: i["due_date"] for i in database.query(read, (app_id,))}
        assert after["Submit the application"] == pulled_in
        assert after["Draft proposal narrative"] == today.isoformat()
        assert after["Prepare budget"] == budget["due_date"]
        # Audited both ways: the row that moved, and the application itself.
        trail = "SELECT 1 FROM audit_log WHERE application_id=? AND summary LIKE ?"
        was = (today + timedelta(days=DEADLINE_DAYS)).isoformat()
        assert database.one(trail, (app_id, "%due date follows the moved deadline"
                                    f" [due_date: {was} -> {pulled_in}]%")) is not None
        assert database.one(trail, (app_id, "%deadline moved%3 checklist due date(s)"
                                    " recomputed, 2 left for review%")) is not None
    page = client.get(f"/applications/{app_id}").get_data(as_text=True)
    assert "The deadline moved" in page and "past the deadline" in page
    assert "deadline moved" in client.get("/applications").get_data(as_text=True)


def test_a_closed_opportunity_is_flagged_without_touching_the_stage(app, client):
    """close_vanished() marks a disappeared item status='closed' — the same state the connector
    writes for one the funder closed, so the UI reports both and infers neither. Flagging must
    never move the application."""
    login(client, "consultant")
    _, oid, application, _ = _shortlist(app, client)
    app_id = application["id"]
    with app.app_context():
        database.execute("UPDATE opportunities SET status='closed' WHERE id=?", (oid,))
    page = client.get(f"/applications/{app_id}").get_data(as_text=True)
    assert "This opportunity is no longer open" in page
    assert "the catalog now lists it as Closed" in page
    assert "opportunity closed" in client.get("/applications").get_data(as_text=True)
    with app.app_context():  # ...and the stage is exactly where it was
        assert database.one("SELECT stage FROM applications WHERE id=?",
                            (app_id,))["stage"] == "shortlisted"


def test_shortlist_returns_to_the_filtered_matches_list(app, client):
    """The operator keeps their place in the ranked list: a successful
    shortlist redirects back to the matches screen with `min_score` intact and
    the new application linked, not off to the application detail screen."""
    login(client, "consultant")
    cid = client_id(app, "RIVER")
    oid = _seed_opp(app)
    resp = post(client, f"/clients/{cid}/shortlist/{oid}?min_score=40", {})
    with app.app_context():
        app_id = database.one("SELECT id FROM applications ORDER BY id"
                              " DESC")["id"]
    assert resp.status_code == 302
    location = resp.headers["Location"]
    assert location.startswith(f"/clients/{cid}/matches")
    assert "min_score=40" in location            # the filter survives the POST
    assert f"shortlisted={app_id}" in location
    page = client.get(location).get_data(as_text=True)
    assert f'href="/applications/{app_id}"' in page   # one click to the work
    assert 'value="40"' in page                       # filter box still set
    # The failure path lands on the same filtered list, not on request.referrer.
    dupe = post(client, f"/clients/{cid}/shortlist/{oid}?min_score=40", {})
    assert dupe.headers["Location"] == f"/clients/{cid}/matches?min_score=40"


def test_duplicate_shortlist_rejected(app, client):
    login(client, "consultant")
    cid, oid, _, _ = _shortlist(app, client)
    page = post(client, f"/clients/{cid}/shortlist/{oid}", {},
                follow_redirects=True).get_data(as_text=True)
    assert "Already shortlisted" in page
    with app.app_context():
        assert database.one("SELECT COUNT(*) n FROM applications WHERE"
                            " client_id=? AND opportunity_id=?",
                            (cid, oid))["n"] == 1


def test_cannot_submit_with_open_required_items(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    post(client, f"/applications/{application['id']}/advance",
         {"target": "preparing"})
    page = post(client, f"/applications/{application['id']}/advance",
                {"target": "submitted"},
                follow_redirects=True).get_data(as_text=True)
    assert "Every required checklist item" in page
    with app.app_context():
        assert database.one("SELECT stage FROM applications WHERE id=?",
                            (application["id"],))["stage"] == "preparing"


def _finish_checklist(app, client, app_id):
    with app.app_context():
        items = database.query(
            "SELECT id FROM checklist_items WHERE application_id=? AND"
            " required=1 AND status='open'", (app_id,))
    for item in items:
        post(client, f"/applications/{app_id}/checklist/{item['id']}",
             {"status": "done"})


def test_detail_gate_matches_the_checklist_it_already_shows(app, client):
    """The detail screen answers 'required items done?' from the rows it has
    just fetched; that answer must track the database, not drift from it."""
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    post(client, f"/applications/{app_id}/advance", {"target": "preparing"})
    page = client.get(f"/applications/{app_id}").get_data(as_text=True)
    assert "Every required checklist item" in page      # blocked, and says so
    _finish_checklist(app, client, app_id)
    page = client.get(f"/applications/{app_id}").get_data(as_text=True)
    assert "Every required checklist item" not in page  # gate now open


def test_full_walk_to_awarded(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    post(client, f"/applications/{app_id}/advance", {"target": "preparing"})
    _finish_checklist(app, client, app_id)
    post(client, f"/applications/{app_id}/advance", {"target": "submitted"})
    with app.app_context():
        row = database.one("SELECT * FROM applications WHERE id=?", (app_id,))
        assert row["stage"] == "submitted"
        assert row["submit_date"] == database.today()
    page = post(client, f"/applications/{app_id}/advance",
                {"target": "awarded", "award_amount": "50000",
                 "award_date": database.today()},
                follow_redirects=True).get_data(as_text=True)
    assert "Award recorded." in page
    with app.app_context():
        row = database.one("SELECT * FROM applications WHERE id=?", (app_id,))
        assert row["stage"] == "awarded" and row["award_amount"] == 50000
        assert database.one(
            "SELECT 1 FROM audit_log WHERE action='stage_change' AND"
            " application_id=? AND summary LIKE '%Submitted -> Awarded%'",
            (app_id,)) is not None
    post(client, f"/applications/{app_id}/advance", {"target": "closed"})
    with app.app_context():
        assert database.one("SELECT stage FROM applications WHERE id=?",
                            (app_id,))["stage"] == "closed"


def test_award_requires_valid_amount(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    post(client, f"/applications/{app_id}/advance", {"target": "preparing"})
    _finish_checklist(app, client, app_id)
    post(client, f"/applications/{app_id}/advance", {"target": "submitted"})
    page = post(client, f"/applications/{app_id}/advance",
                {"target": "awarded", "award_amount": "-5",
                 "award_date": database.today()},
                follow_redirects=True).get_data(as_text=True)
    assert "positive number" in page
    with app.app_context():
        row = database.one("SELECT * FROM applications WHERE id=?", (app_id,))
        assert row["stage"] == "submitted" and row["award_amount"] is None


def test_illegal_jump_blocked(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    page = post(client, f"/applications/{application['id']}/advance",
                {"target": "awarded", "award_amount": "1",
                 "award_date": database.today()},
                follow_redirects=True).get_data(as_text=True)
    assert "Cannot move from" in page


def test_decline_branch(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    post(client, f"/applications/{app_id}/advance", {"target": "preparing"})
    _finish_checklist(app, client, app_id)
    post(client, f"/applications/{app_id}/advance", {"target": "submitted"})
    post(client, f"/applications/{app_id}/advance",
         {"target": "declined", "decline_reason": "Board pivoted"})
    with app.app_context():
        row = database.one("SELECT * FROM applications WHERE id=?", (app_id,))
        assert row["stage"] == "declined"
        assert row["decline_reason"] == "Board pivoted"
        assert row["declined_date"] == database.today()


def test_grantee_read_only_scoping(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)  # RIVER's application
    app_id = application["id"]
    client.get("/logout")
    login(client, "grantee")  # RIVER portal user
    assert client.get(f"/applications/{app_id}").status_code == 200
    resp = post(client, f"/applications/{app_id}/advance",
                {"target": "preparing"})
    assert resp.status_code == 403
    page = client.get("/applications").get_data(as_text=True)
    assert "Food Security Initiative" in page


def test_grantee_cannot_see_other_clients_application(app, client):
    login(client, "consultant")
    cid = client_id(app, "CEDAR")
    oid = _seed_opp(app, source_key="pack", close_days=30)
    post(client, f"/clients/{cid}/shortlist/{oid}", {})
    with app.app_context():
        app_id = database.one("SELECT id FROM applications ORDER BY id DESC")["id"]
    client.get("/logout")
    login(client, "grantee")  # RIVER user; CEDAR's application must 404
    assert client.get(f"/applications/{app_id}").status_code == 404


# --- due_date provenance (due_date_source / due_date_edited_at) -------------
# generate_checklist stamps every row 'derived'; reconcile decides movability
# from that column, not by re-deriving and comparing (which has a UTC-vs-local
# floor hole). A pre-column row (source NULL) falls back to the old comparison.

def _checklist_by_title(app_id):
    """{title: row} for one application's checklist (call inside app_context)."""
    return {i["title"]: i for i in database.query(
        "SELECT * FROM checklist_items WHERE application_id=?", (app_id,))}


def test_generated_checklist_items_are_stamped_derived(app, client):
    """Every generated row is marked machine-derived (edited_at still NULL), so
    'is this row hand-adjusted?' is an exact column read rather than inferred."""
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    with app.app_context():
        items = database.query(
            "SELECT * FROM checklist_items WHERE application_id=?",
            (application["id"],))
    assert items  # the template produced rows
    assert all(i["due_date_source"] == "derived" for i in items)
    assert all(i["due_date_edited_at"] is None for i in items)


def test_deadline_shift_moves_derived_but_never_manual(app, client):
    """A derived row follows a moved deadline; a 'manual' row is skipped by the
    column even when its due date happens to equal the old derivation — the
    protection is the source flag, not a value comparison."""
    from app import pipeline

    login(client, "consultant")
    _, oid, application, _ = _shortlist(app, client)
    app_id = application["id"]
    today = date.today()
    old_close = (today + timedelta(days=DEADLINE_DAYS)).isoformat()
    new_close = (today + timedelta(days=5)).isoformat()
    with app.app_context():
        draft = _checklist_by_title(app_id)["Draft proposal narrative"]
        assert draft["due_date"] == (today + timedelta(days=31)).isoformat()
        # Hand it to a human without changing its value: same date, source flips.
        database.execute(
            "UPDATE checklist_items SET due_date_source='manual' WHERE id=?",
            (draft["id"],))
        # Submit, Prepare budget, Collect letters move; Draft (manual) + SAM (done) do not.
        assert pipeline.reconcile_due_dates([(oid, old_close, new_close)]) == 3
        after = _checklist_by_title(app_id)
    assert after["Submit the application"]["due_date"] == new_close
    assert after["Draft proposal narrative"]["due_date"] \
        == (today + timedelta(days=31)).isoformat()  # untouched: the column protects it


def test_legacy_null_source_row_still_reconciles(app, client):
    """A row created before migration 004 (due_date_source NULL) keeps
    reconciling via the fallback: it still equals the old-close derivation, so
    it is recognized as derived and follows the moved deadline."""
    from app import pipeline

    login(client, "consultant")
    _, oid, application, _ = _shortlist(app, client)
    app_id = application["id"]
    today = date.today()
    old_close = (today + timedelta(days=DEADLINE_DAYS)).isoformat()
    new_close = (today + timedelta(days=5)).isoformat()
    with app.app_context():
        submit = _checklist_by_title(app_id)["Submit the application"]
        # Simulate a pre-column row: strip the source stamp, keep the value.
        database.execute(
            "UPDATE checklist_items SET due_date_source=NULL WHERE id=?",
            (submit["id"],))
        pipeline.reconcile_due_dates([(oid, old_close, new_close)])
        after = _checklist_by_title(app_id)["Submit the application"]
    assert after["due_date"] == new_close  # fallback recognized it as derived


def test_null_new_close_clears_a_derived_due_date_and_audits_it(app, client):
    """Item 17: a close_date going NULL clears DERIVED due dates only ('no
    deadline, no derived date'), audited via update_row; a 'manual' date a human
    set is left in place, and a cleared row stays flagged 'derived'."""
    from app import pipeline

    login(client, "consultant")
    _, oid, application, _ = _shortlist(app, client)
    app_id = application["id"]
    today = date.today()
    old_close = (today + timedelta(days=DEADLINE_DAYS)).isoformat()
    with app.app_context():
        rows = _checklist_by_title(app_id)
        submit, draft = rows["Submit the application"], rows["Draft proposal narrative"]
        was = submit["due_date"]
        # Draft is hand-set: a NULL deadline must not clear it.
        database.execute(
            "UPDATE checklist_items SET due_date_source='manual' WHERE id=?",
            (draft["id"],))
        pipeline.reconcile_due_dates([(oid, old_close, None)])
        after = _checklist_by_title(app_id)
        assert after["Submit the application"]["due_date"] is None
        assert after["Submit the application"]["due_date_source"] == "derived"  # still derived
        assert after["Draft proposal narrative"]["due_date"] == draft["due_date"]  # untouched
        cleared = database.one(
            "SELECT 1 FROM audit_log WHERE application_id=? AND summary LIKE ?",
            (app_id, "%Submit the application': due date follows the moved"
                     f" deadline [due_date: {was} -> NULL]%"))
        assert cleared is not None


def test_generated_checklist_items_carry_their_template_key(app, client):
    """Item 21: generate_checklist stamps each doc-bearing row with the
    template's stable key (template_key), so auto-complete links by key rather
    than by a renameable title. Rows with no generated document carry no key."""
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    with app.app_context():
        rows = _checklist_by_title(application["id"])
    assert rows["Prepare budget"]["template_key"] == "budget"
    assert rows["Draft proposal narrative"]["template_key"] == "narrative"
    assert rows["Submit the application"]["template_key"] is None


def test_floor_hole_derived_row_now_moves_via_the_source_column(app, client):
    """Item 13, red under the old re-derive comparison: created_at is UTC where
    the generator floored on the local date, so west of UTC a genuinely derived
    row re-derives a day late and the old comparison mis-flags it as
    hand-adjusted — leaving a stale date the deadline says is wrong. The
    due_date_source column makes 'derived' exact, so the row now moves."""
    from app import pipeline

    login(client, "consultant")
    _, oid, application, _ = _shortlist(app, client)
    app_id = application["id"]
    today = date.today()
    floored = today.isoformat()
    tomorrow = (today + timedelta(days=1)).isoformat()
    new_close = (today + timedelta(days=10)).isoformat()
    with app.app_context():
        submit = _checklist_by_title(app_id)["Submit the application"]
        # A generated (days_before=0) row floored to today, but whose created_at
        # UTC date is tomorrow — the floor hole. Re-deriving from old_close=today
        # with that later floor yields tomorrow != today, so the OLD comparison
        # calls it hand-adjusted and skips it; the column says 'derived'.
        database.execute(
            "UPDATE checklist_items SET due_date=?, created_at=? WHERE id=?",
            (floored, tomorrow + "T00:00:00Z", submit["id"]))
        pipeline.reconcile_due_dates([(oid, floored, new_close)])
        after = _checklist_by_title(app_id)["Submit the application"]
    assert after["due_date"] == new_close  # source='derived' moved it; old logic would not
