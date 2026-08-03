"""Document generation: golden content, honest placeholders, escaping, draft
review, staleness + regenerate, checklist auto-completion, packet, scoping."""

from app import db as database
from app import spec

from conftest import get_csrf, login, post
from test_pipeline import _shortlist


def _generate(client, app_id, doc_type="loi"):
    return post(client, f"/applications/{app_id}/documents/generate",
                {"doc_type": doc_type}, follow_redirects=True)


def _docs(app, app_id):
    with app.app_context():
        return database.query(
            "SELECT * FROM generated_documents WHERE application_id=?"
            " ORDER BY id", (app_id,))


def _item(app, app_id, title):
    with app.app_context():
        return database.one(
            "SELECT * FROM checklist_items WHERE application_id=? AND title=?",
            (app_id, title))


def test_loi_fills_from_profile_and_opportunity(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    page = _generate(client, application["id"]).get_data(as_text=True)
    assert "Letter of Intent — Food Security Initiative" in page
    assert "Riverbend Food Alliance" in page
    assert "Regional food security programs" in page  # mission, already entered
    # Nothing invented: the project paragraph is an explicit placeholder.
    assert "[ADD: 2-3 sentences on the specific project" in page


def test_boilerplate_uses_profile_facts(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    page = _generate(client, application["id"],
                     "boilerplate").get_data(as_text=True)
    assert "Nonprofit (501(c)(3))" in page
    assert "SAM.gov / UEI registered" in page
    assert "[ADD: EIN — use Prefill from EIN]" in page  # not entered yet


def test_generation_is_deterministic(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    _generate(client, application["id"])
    _generate(client, application["id"])
    with app.app_context():
        bodies = [r["body_md"] for r in database.query(
            "SELECT body_md FROM generated_documents WHERE application_id=?",
            (application["id"],))]
    assert len(bodies) == 2 and bodies[0] == bodies[1]


def test_embedded_html_never_executes(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    with app.app_context():
        database.execute(
            "UPDATE clients SET mission='<script>alert(1)</script> honest"
            " mission' WHERE id=?", (application["client_id"],))
    page = _generate(client, application["id"]).get_data(as_text=True)
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page


def test_download_and_audit(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    _generate(client, application["id"])
    with app.app_context():
        doc_id = database.one("SELECT id FROM generated_documents")["id"]
    resp = client.get(
        f"/applications/{application['id']}/documents/{doc_id}/download")
    assert resp.mimetype == "text/markdown"
    assert b"Letter of Intent" in resp.data
    with app.app_context():
        assert database.one(
            "SELECT 1 FROM audit_log WHERE action='export' AND"
            " entity_type='generated_documents'") is not None


def test_draft_banner_and_review_flow(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    with app.app_context():
        from app import documents, profiles
        profile = profiles.load(application["client_id"])
        opp = database.one("SELECT * FROM opportunities WHERE id=?",
                           (application["opportunity_id"],))
        doc_id = documents.generate("loi", profile, opp, application,
                                    is_draft=True,
                                    body_md="# Draft LOI\nmachine text")
    url = f"/applications/{application['id']}/documents/{doc_id}"
    page = client.get(url).get_data(as_text=True)
    assert "DRAFT" in page and "has not been reviewed" in page
    post(client, f"{url}/reviewed", {})
    page = client.get(url).get_data(as_text=True)
    assert "has not been reviewed" not in page


def test_grantee_views_but_cannot_generate(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    _generate(client, application["id"])
    with app.app_context():
        doc_id = database.one("SELECT id FROM generated_documents")["id"]
    client.get("/logout")
    login(client, "grantee")
    url = f"/applications/{application['id']}/documents/{doc_id}"
    assert client.get(url).status_code == 200
    resp = post(client, f"/applications/{application['id']}/documents/generate",
                {"doc_type": "loi"})
    assert resp.status_code == 403
    resp = post(client, f"/applications/{application['id']}/documents/packet",
                {})
    assert resp.status_code == 403


def test_stale_document_is_bannered_and_regenerates(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    _generate(client, app_id, "boilerplate")
    doc_id = _docs(app, app_id)[0]["id"]
    url = f"/applications/{app_id}/documents/{doc_id}"
    assert "Out of date" not in client.get(url).get_data(as_text=True)
    with app.app_context():
        database.execute("UPDATE clients SET mission=? WHERE id=?",
                         ("Feeding the whole valley", application["client_id"]))
    page = client.get(url).get_data(as_text=True)
    assert "Out of date" in page and "Regenerate" in page
    fresh = _generate(client, app_id, "boilerplate").get_data(as_text=True)
    assert "Feeding the whole valley" in fresh and "Out of date" not in fresh
    assert len(_docs(app, app_id)) == 2   # superseded version kept, not lost


def test_sync_timestamps_alone_never_mark_a_document_stale(app, client):
    """A sweep writes last_seen on every opportunity it sees and db.update_row
    stamps updated_at alongside it, so both opportunity clocks move on records
    nothing changed about. Only real content divergence may banner."""
    login(client, "consultant")
    _, opp_id, application, _ = _shortlist(app, client)
    app_id = application["id"]
    _generate(client, app_id, "cover_sheet")
    doc_id = _docs(app, app_id)[0]["id"]
    with app.app_context():
        database.update_row("opportunities", opp_id,   # what a sweep does
                            {"last_seen": "2099-01-01T00:00:00Z"},
                            audit_action=None)
        opp = database.one("SELECT * FROM opportunities WHERE id=?", (opp_id,))
    assert opp["last_seen"] == "2099-01-01T00:00:00Z"
    page = client.get(
        f"/applications/{app_id}/documents/{doc_id}").get_data(as_text=True)
    assert "Out of date" not in page


def test_generating_a_document_completes_its_item_one_way(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    budget = _item(app, app_id, "Prepare budget")
    assert budget["status"] == "open"
    page = _generate(client, app_id, "budget_summary").get_data(as_text=True)
    assert "Checklist done: Prepare budget." in page
    assert _item(app, app_id, "Prepare budget")["status"] == "done"
    assert _item(app, app_id, "Draft proposal narrative")["status"] == "open"
    _generate(client, app_id, "budget_summary")   # repeat = no-op, no reflip
    with app.app_context():
        flips = database.query(
            "SELECT * FROM audit_log WHERE entity_type='checklist_items' AND"
            " entity_id=? AND summary LIKE '%done automatically%'",
            (budget["id"],))
    assert len(flips) == 1
    assert flips[0]["actor_id"] is not None   # audited and attributed
    assert "status: open -> done" in flips[0]["summary"]
    # A human's 'na' is never overridden and never reopened.
    narrative = _item(app, app_id, "Draft proposal narrative")
    post(client, f"/applications/{app_id}/checklist/{narrative['id']}",
         {"status": "na"})
    _generate(client, app_id, "answers_workbook")
    assert _item(app, app_id, "Draft proposal narrative")["status"] == "na"


def test_reviewing_a_draft_completes_its_checklist_item(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    with app.app_context():
        from app import documents, profiles
        doc_id = documents.generate(
            "answers_workbook", profiles.load(application["client_id"]),
            database.one("SELECT * FROM opportunities WHERE id=?",
                         (application["opportunity_id"],)),
            application, is_draft=True, body_md="# Narrative\nmachine text")
    url = f"/applications/{app_id}/documents/{doc_id}"
    post(client, f"{url}/reviewed", {})
    assert _item(app, app_id, "Draft proposal narrative")["status"] == "done"
    # A reviewed machine draft never came from a generator, so a text diff
    # would banner it forever: it is excluded instead.
    assert "Out of date" not in client.get(url).get_data(as_text=True)


def test_full_packet_is_one_click_and_re_runs_cheaply(app, client):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    page = post(client, f"/applications/{app_id}/documents/packet", {},
                follow_redirects=True).get_data(as_text=True)
    assert f"Packet: {len(spec.GEN_DOC_TYPE_KEYS)} document(s) generated" in page
    assert sorted(d["doc_type"] for d in _docs(app, app_id)) \
        == sorted(spec.GEN_DOC_TYPE_KEYS)
    for title in ("Prepare budget", "Draft proposal narrative"):
        assert _item(app, app_id, title)["status"] == "done"
    page = post(client, f"/applications/{app_id}/documents/packet", {},
                follow_redirects=True).get_data(as_text=True)
    assert "Packet: 0 document(s) generated" in page   # nothing changed
    assert len(_docs(app, app_id)) == len(spec.GEN_DOC_TYPE_KEYS)


# --- provenance (item 20) + template_key auto-complete (item 21) ------------


def test_provenance_is_read_from_the_column_not_the_audit_marker(app, client):
    """Item 20: an AI draft is stamped provenance='ai_assisted' at creation and
    read back from that column — even with the [DRAFT] audit marker gone, so
    nothing depends on parsing the summary going forward."""
    from app import documents, profiles
    from app.blueprints import documents_ui

    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    with app.app_context():
        doc_id = documents.generate(
            "loi", profiles.load(application["client_id"]),
            database.one("SELECT * FROM opportunities WHERE id=?",
                         (application["opportunity_id"],)),
            application, is_draft=True, body_md="# Draft\nmachine")
        assert database.one("SELECT provenance FROM generated_documents"
                            " WHERE id=?", (doc_id,))["provenance"] \
            == "ai_assisted"
        database.execute(  # strip the marker: the column must stand alone
            "UPDATE audit_log SET summary='document generated' WHERE"
            " entity_type='generated_documents' AND entity_id=?", (doc_id,))
        assert documents_ui._ai_assisted(doc_id) is True


def test_legacy_null_provenance_falls_back_to_audit_marker(app, client):
    """Item 20 fallback: a pre-004 row (provenance NULL) keeps its AI-assisted
    status, recovered from the [DRAFT] audit summary the marker still writes."""
    from app import documents, profiles
    from app.blueprints import documents_ui

    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    with app.app_context():
        doc_id = documents.generate(
            "loi", profiles.load(application["client_id"]),
            database.one("SELECT * FROM opportunities WHERE id=?",
                         (application["opportunity_id"],)),
            application, is_draft=True, body_md="# Draft\nmachine")
        database.execute(  # simulate a row created before the column existed
            "UPDATE generated_documents SET provenance=NULL WHERE id=?",
            (doc_id,))
        assert documents_ui._ai_assisted(doc_id) is True


def test_a_plain_generated_document_is_provenance_generated(app, client):
    """Item 20: a non-draft document records provenance='generated' and is not
    read as AI-assisted."""
    from app.blueprints import documents_ui

    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    _generate(client, app_id, "loi")
    with app.app_context():
        doc = database.one("SELECT * FROM generated_documents WHERE"
                           " application_id=?", (app_id,))
        assert doc["provenance"] == "generated"
        assert documents_ui._ai_assisted(doc["id"]) is False


def test_renamed_template_title_still_auto_completes_via_key(app, client,
                                                             monkeypatch):
    """Item 21: the checklist row is linked by its stable template_key, so
    after the template entry's title is renamed a newly-generated document
    still auto-completes the (still old-titled) stored row — a title match
    would now miss it."""
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    entry = next(e for e in spec.CHECKLIST_TEMPLATE
                 if e.get("doc_type") == "budget_summary")
    monkeypatch.setitem(entry, "title", "Prepare the project budget")
    _generate(client, app_id, "budget_summary")
    assert _item(app, app_id, "Prepare budget")["status"] == "done"


def test_legacy_null_template_key_auto_completes_by_title(app, client):
    """Item 21 fallback: a pre-004 row (template_key NULL) still auto-completes
    by its title, so existing checklists keep working."""
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    with app.app_context():
        database.execute(  # simulate a row created before the column existed
            "UPDATE checklist_items SET template_key=NULL WHERE"
            " application_id=? AND title='Prepare budget'", (app_id,))
    _generate(client, app_id, "budget_summary")
    assert _item(app, app_id, "Prepare budget")["status"] == "done"


def test_packet_action_is_reachable_from_application_detail(app, client):
    """A consultant with zero documents still reaches the packet action: the
    button lives on the application, not on a document that may not exist."""
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    assert len(_docs(app, app_id)) == 0
    page = client.get(f"/applications/{app_id}").get_data(as_text=True)
    assert "Generate full packet" in page
    assert f"/applications/{app_id}/documents/packet" in page
    post(client, f"/applications/{app_id}/documents/packet", {},
         follow_redirects=True)
    assert sorted(d["doc_type"] for d in _docs(app, app_id)) \
        == sorted(spec.GEN_DOC_TYPE_KEYS)
