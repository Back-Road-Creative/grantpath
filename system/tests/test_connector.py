"""Grants.gov connector against recorded fixtures: normalization, upsert,
idempotency, quarantine, closing rules, and failure atomicity. No network."""

import copy
import io
import json
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app import catalog
from app import db as database
from app import grants_gov, spec

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH2 = json.loads((FIXTURES / "search2_posted.json").read_text())
DETAIL = json.loads((FIXTURES / "fetch_opportunity.json").read_text())


def _detail_for(record_id):
    """The recorded detail for 361403; a synthetic minimal one otherwise."""
    if str(record_id) == "361403":
        return DETAIL
    return {"errorcode": 0, "msg": "Webservice Succeeds",
            "data": {"id": record_id, "synopsis": {
                "synopsisDesc": f"Synthetic synopsis for {record_id}.",
                "applicantTypes": [{"id": "12", "description": "501c3"}],
                "fundingActivityCategories": [{"id": "ED",
                                               "description": "Education"}],
                "awardFloor": 10_000, "awardCeiling": 50_000,
                "responseDate": "Sep 30, 2026 12:00:00 AM EDT"}}}


def make_fetcher(search_response=SEARCH2, fail_on_detail=None):
    calls = {"search2": 0, "fetchOpportunity": 0}

    def fetch(endpoint, payload):
        calls[endpoint] += 1
        if endpoint == "search2":
            page = copy.deepcopy(search_response)
            start = payload.get("startRecordNum", 0)
            hits = page["data"].get("oppHits") or []
            page["data"]["oppHits"] = hits[start:start + payload["rows"]]
            page["data"]["hitCount"] = len(hits)
            return page
        if fail_on_detail is not None and calls["fetchOpportunity"] >= fail_on_detail:
            raise OSError("connection reset by upstream")
        return copy.deepcopy(_detail_for(payload["opportunityId"]))

    fetch.calls = calls
    return fetch


def _no_sleep(_seconds):
    pass


def _sync(fetcher, **kwargs):
    return catalog.run_sync(fetcher=fetcher, sleep=_no_sleep, **kwargs)


def test_sweep_upserts_and_details(app):
    with app.app_context():
        run = _sync(make_fetcher())
        assert run["status"] == "ok"
        assert run["added"] == 5 and run["quarantined"] == 0
        row = database.one(
            "SELECT * FROM opportunities WHERE source_record_id='361403'")
        assert row["opp_number"] == "HHS-2026-ACL-AOD-DFLA-0025"
        assert row["status"] == "posted" and row["geography"] == "US"
        # Detail fetch enriched the record from the recorded fixture.
        assert row["synopsis"] and "<" not in row["synopsis"]
        assert row["amount_floor"] == 1_000_000
        assert row["amount_ceiling"] == 1_200_000
        assert row["close_date"] == "2026-08-03"
        assert row["category"] == "social_services"
        assert row["detail_synced_at"] is not None
        kinds = [r["org_type"] for r in database.query(
            "SELECT org_type FROM opportunity_org_types WHERE opportunity_id=?"
            " ORDER BY org_type", (row["id"],))]
        assert "nonprofit_501c3" in kinds and "tribal" in kinds


def test_second_run_is_idempotent(app):
    with app.app_context():
        _sync(make_fetcher())
        run = _sync(make_fetcher())
        assert (run["added"], run["updated"], run["closed"]) == (0, 0, 0)


def test_malformed_hit_quarantined_not_fatal(app):
    with app.app_context():
        broken = copy.deepcopy(SEARCH2)
        broken["data"]["oppHits"][2]["title"] = ""
        run = _sync(make_fetcher(broken))
        assert run["status"] == "ok"
        assert run["added"] == 4 and run["quarantined"] == 1


def test_vanished_closed_only_on_full_sweep(app):
    with app.app_context():
        _sync(make_fetcher())
        shrunk = copy.deepcopy(SEARCH2)
        dropped = shrunk["data"]["oppHits"].pop()  # one item vanishes upstream
        shrunk["data"]["hitCount"] = 4
        run = _sync(make_fetcher(shrunk), full_sweep=False)
        assert run["closed"] == 0  # partial sync: never closes
        run = _sync(make_fetcher(shrunk), full_sweep=True)
        assert run["closed"] == 1
        row = database.one(
            "SELECT status, closed_reason FROM opportunities WHERE"
            " source_record_id=?", (str(dropped["id"]),))
        assert row["status"] == "closed"
        # Closed by vanishing from the feed, marked as such — a funder-marked
        # close would arrive as an upsert and leave closed_reason NULL, so the
        # two are distinguishable.
        assert row["closed_reason"] == "vanished"
        survivor = database.one(
            "SELECT closed_reason FROM opportunities WHERE source_record_id=?",
            (str(shrunk["data"]["oppHits"][0]["id"]),))
        assert survivor["closed_reason"] is None  # still open: no reason set


def test_failed_run_rolls_back_catalog(app):
    with app.app_context():
        run = _sync(make_fetcher(fail_on_detail=3))
        assert run["status"] == "failed"
        assert "OSError" in run["message"]
        assert database.one(
            "SELECT COUNT(*) n FROM opportunities o JOIN sources s ON"
            " s.id=o.source_id WHERE s.source_key='grants_gov'")["n"] == 0
        # The failed run row survives the rollback for the operator to see.
        assert database.one("SELECT COUNT(*) n FROM sync_runs")["n"] == 1


def _pending_details():
    return database.one("SELECT COUNT(*) n FROM opportunities WHERE"
                        " detail_synced_at IS NULL")["n"]


def test_detail_backlog_drains_inside_the_run(app):
    """The cap is a batch size, not a per-run ceiling: what phase 3 defers,
    phase 5 drains — no human pressing Sync again to finish the catalog."""
    with app.app_context():
        fetcher = make_fetcher()
        run = _sync(fetcher, detail_cap=2)
        assert run["status"] == "ok" and run["message"] is None
        assert _pending_details() == 0
        assert fetcher.calls["fetchOpportunity"] == 5


def test_detail_cap_defers_with_note_when_the_drain_budget_is_spent(app):
    """A run bounded by its budget still reports the remainder, and the next
    run picks it up without re-adding anything."""
    with app.app_context():
        run = _sync(make_fetcher(), detail_cap=2, drain_budget=0)
        assert run["status"] == "ok" and "deferred" in (run["message"] or "")
        assert _pending_details() == 3
        run = _sync(make_fetcher(), detail_cap=200)
        assert run["added"] == 0
        assert _pending_details() == 0


def test_a_failed_drain_keeps_the_committed_sweep(app):
    """Phase 5 runs after the sweep committed, so an upstream failure there
    costs the run its remaining enrichment, not its catalog changes."""
    with app.app_context():
        run = _sync(make_fetcher(fail_on_detail=4), detail_cap=2)
        assert run["status"] == "ok" and run["added"] == 5
        assert "stopped early" in run["message"] and "OSError" in run["message"]
        assert _pending_details() == 3


def test_sync_ui_and_audit(app, client):
    from conftest import login, post
    login(client, "consultant")
    page = client.get("/sources").get_data(as_text=True)
    assert "Grants.gov (federal)" in page and "Grants.gov API" in page
    with app.app_context():
        sid = database.one("SELECT id FROM sources WHERE source_key="
                           "'grants_gov'")["id"]
    # The UI button hits the real engine; monkeypatch the fetcher via CLI-less
    # route would go online, so call the engine directly and check the audit.
    with app.app_context():
        catalog.run_sync(fetcher=make_fetcher(), sleep=_no_sleep)
        entry = database.one("SELECT * FROM audit_log WHERE action='sync'"
                             " ORDER BY id DESC")
        assert entry is not None and "sync ok" in entry["summary"]
        assert entry["entity_id"] == sid


def test_network_never_holds_the_write_lock(app):
    """transaction() opens BEGIN IMMEDIATE — SQLite's exclusive write lock.
    Every HTTP call and every politeness pause must happen outside it, or one
    sync blocks every other writer in the app for minutes. Pinned two ways:
    no transaction is open when the engine calls out, and a second connection
    can actually commit mid-sync. detail_cap=2 leaves a backlog, so phase 5's
    fetches are covered too."""
    from flask import g

    inner = make_fetcher()
    depths, committed = [], []

    def fetch(endpoint, payload):
        depths.append(getattr(g, "txn_depth", 0))
        if endpoint == "fetchOpportunity" and not committed:
            other = sqlite3.connect(app.config["DATABASE"], timeout=0.5)
            other.execute(
                "INSERT INTO audit_log (action, entity_type, summary,"
                " created_at) VALUES ('update','probe','writer probe','now')")
            other.commit()
            other.close()
            committed.append(True)
        return inner(endpoint, payload)

    def sleeper(_seconds):
        depths.append(getattr(g, "txn_depth", 0))

    with app.app_context():
        run = catalog.run_sync(fetcher=fetch, sleep=sleeper, detail_cap=2)
        assert run["status"] == "ok" and run["added"] == 5
        assert depths and set(depths) == {0}  # never called under a txn
        assert committed  # the probe writer really did commit mid-sync
        assert database.one("SELECT COUNT(*) n FROM audit_log WHERE"
                            " entity_type='probe'")["n"] == 1


def test_unchanged_rows_cost_one_batched_write(app):
    """An idempotent re-sync must not count updates, must not write an audit
    row per opportunity, and must not issue a per-row UPDATE (each one fires
    opportunities_fts_au and re-tokenizes the whole synopsis)."""
    with app.app_context():
        _sync(make_fetcher())
        before = database.one("SELECT COUNT(*) n FROM audit_log")["n"]
        statements = []
        database.get_db().set_trace_callback(statements.append)
        run = _sync(make_fetcher())
        database.get_db().set_trace_callback(None)
        assert (run["added"], run["updated"], run["closed"]) == (0, 0, 0)
        # Only the run-level 'sync ok' entry; catalog rows are never audited.
        assert database.one("SELECT COUNT(*) n FROM audit_log")["n"] == before + 1
        updates = [s for s in statements if s.startswith("UPDATE opportunities")]
        # No per-row UPDATE. A per-row write targets one row by primary key
        # (WHERE id=<n>); the 3.12+ trace expands the bound parameter, so the
        # old "WHERE id=?" literal never matched and the check was vacuous. The
        # batched writes target rows set-wise (WHERE source_id=... IN (...)).
        assert [s for s in updates if "WHERE id=" in s] == []
        # Batched, not one-per-row: assert a bound on the *distinct* statements,
        # not an exact count. Under a concurrent suite the trace re-captured the
        # same two batched statements, so `len(updates) == 2` flapped (seen as
        # 17); the distinct set does not. A per-row regression emits one UPDATE
        # per opportunity, so the distinct count would climb toward the row count.
        rows = database.one("SELECT COUNT(*) n FROM opportunities")["n"]
        assert len(set(updates)) <= 2 < rows  # bump + set-based close, << rows


def test_partial_sweep_never_closes_even_when_upstream_returns_nothing(app):
    """The full_sweep guard, not the sweep's contents, is what licenses a
    close — an empty partial result set closes nothing."""
    empty = copy.deepcopy(SEARCH2)
    empty["data"]["oppHits"] = []
    empty["data"]["hitCount"] = 0
    with app.app_context():
        _sync(make_fetcher())
        open_now = ("SELECT COUNT(*) n FROM opportunities o JOIN sources s ON"
                    " s.id=o.source_id WHERE s.source_key='grants_gov' AND"
                    " o.status='posted'")
        posted = database.one(open_now)["n"]
        assert posted == 5
        run = _sync(make_fetcher(empty), full_sweep=False)
        assert run["closed"] == 0
        assert database.one(open_now)["n"] == posted  # nothing touched
        run = _sync(make_fetcher(empty), full_sweep=True)
        assert run["closed"] == posted
        assert database.one(open_now)["n"] == 0


def _script_urlopen(monkeypatch, outcomes):
    """urlopen walks `outcomes`: raise an exception, return bytes. -> attempts."""
    calls = []

    def fake(request, timeout=None):
        calls.append(request.full_url)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return io.BytesIO(outcome)  # BytesIO is already a context manager

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return calls


def test_http_fetch_retries_transient_faults_and_stays_polite(monkeypatch):
    """A reset, then a 5xx, then success: one fetch, three attempts, and no
    wait shorter than the politeness pause — backoff extends the pacing, it
    never undercuts it into a hammer. `sleep` is injected, so nothing waits."""
    waits = []
    calls = _script_urlopen(monkeypatch, [
        urllib.error.URLError("connection reset"),
        urllib.error.HTTPError("http://x", 503, "unavailable", None, None),
        b'{"errorcode": 0, "data": {"ok": true}}'])
    data = grants_gov.http_fetch("search2", {"rows": 1}, sleep=waits.append)
    assert data["data"]["ok"] is True and len(calls) == 3
    assert waits == [spec.SYNC_REQUEST_PAUSE, spec.SYNC_REQUEST_PAUSE * 2]


def test_http_fetch_refuses_a_4xx_and_caps_the_transient_ones(monkeypatch):
    """A 4xx is our request being wrong — repeating it is pure hammering, so
    it raises on the first attempt. A transient fault retries, but bounded."""
    waits = []
    calls = _script_urlopen(monkeypatch, [
        urllib.error.HTTPError("http://x", 400, "bad request", None, None)])
    with pytest.raises(urllib.error.HTTPError):
        grants_gov.http_fetch("search2", {"rows": 1}, sleep=waits.append)
    assert len(calls) == 1 and waits == []
    calls = _script_urlopen(monkeypatch, [urllib.error.URLError("down")] * 9)
    with pytest.raises(urllib.error.URLError):
        grants_gov.http_fetch("search2", {"rows": 1}, sleep=waits.append)
    assert len(calls) == grants_gov.HTTP_MAX_ATTEMPTS
    assert len(waits) == grants_gov.HTTP_MAX_ATTEMPTS - 1  # none after the last


def test_date_range_rounds_up_and_refuses_an_uncoverable_gap():
    """Rounding down would silently skip whatever was posted in the days the
    shorter bucket left out, so every answer covers at least the real gap."""
    now = datetime(2026, 7, 21, tzinfo=timezone.utc)
    assert grants_gov.date_range_since("2026-07-20T00:00:00Z", now) == "3"
    assert grants_gov.date_range_since("2026-07-07T00:00:00Z", now) == "14"
    assert grants_gov.date_range_since(None, now) is None       # never synced
    assert grants_gov.date_range_since("garbage", now) is None
    assert grants_gov.date_range_since("2026-01-01T00:00:00Z", now) is None


def test_quick_sync_can_never_close_anything(app):
    """The safety proof for quick sync. A date-filtered sweep sees only what
    was posted recently, so everything absent from it is missing without being
    gone. Even when the filtered sweep comes back completely empty, nothing
    closes: the run carries full_sweep=0, which is what licenses a close."""
    from app.blueprints.sync import quick_sync_kwargs

    empty = copy.deepcopy(SEARCH2)
    empty["data"]["oppHits"], empty["data"]["hitCount"] = [], 0
    open_now = ("SELECT COUNT(*) n FROM opportunities o JOIN sources s ON"
                " s.id=o.source_id WHERE s.source_key='grants_gov' AND"
                " o.status='posted'")
    with app.app_context():
        _sync(make_fetcher())
        assert database.one(open_now)["n"] == 5
        payloads, inner = [], make_fetcher(empty)

        def spy(endpoint, payload):
            payloads.append(payload)
            return inner(endpoint, payload)

        kwargs = quick_sync_kwargs(fetcher=spy)
        assert kwargs["full_sweep"] is False
        run = catalog.run_sync(sleep=_no_sleep, **kwargs)
        assert run["status"] == "ok" and run["closed"] == 0
        assert run["full_sweep"] == 0            # interlock recorded on the run
        assert database.one(open_now)["n"] == 5  # ...and nothing was touched
        assert payloads[0]["dateRange"] == "3"   # narrowest covering bucket


def _notice_fetcher(deadline, title):
    """A sweep where record 361403 carries `title` and closes on `deadline` (a date). The title is
    what makes the second run re-fetch the detail — close_date is detail-owned, so a shallow
    re-sweep never moves it."""
    hits = copy.deepcopy(SEARCH2)
    hits["data"]["oppHits"][0]["title"] = title
    detail = copy.deepcopy(DETAIL)
    detail["data"]["synopsis"]["responseDate"] = deadline.strftime("%b %d, %Y") + " 12:00:00 AM EDT"
    inner = make_fetcher(hits)

    def fetch(endpoint, payload):
        if endpoint == "fetchOpportunity" and payload["opportunityId"] == 361403:
            return copy.deepcopy(detail)
        return inner(endpoint, payload)
    return fetch


def test_a_moved_deadline_reaches_the_checklists_through_a_real_sync(app):
    """End-to-end wiring: a funder moving a deadline must reach the checklist the consultant works
    from, through the detail-fetch path that actually owns close_date."""
    from datetime import date, timedelta

    from app import pipeline

    far, near = date.today() + timedelta(days=60), date.today() + timedelta(days=9)
    with app.app_context():
        _sync(_notice_fetcher(far, "Financial Literacy Notice"))
        opp = database.one("SELECT * FROM opportunities WHERE source_record_id='361403'")
        assert opp["close_date"] == far.isoformat()
        cid = database.one("SELECT id FROM clients ORDER BY id")["id"]
        app_id, error = pipeline.shortlist(cid, opp["id"])
        assert error is None
        submit = ("SELECT * FROM checklist_items WHERE application_id=? AND"
                  " title='Submit the application'")
        assert database.one(submit, (app_id,))["due_date"] == far.isoformat()
        # The funder revises the notice and pulls the deadline seven weeks in.
        run = _sync(_notice_fetcher(near, "Financial Literacy Notice (revised)"))
        assert run["status"] == "ok"
        assert "recomputed from moved deadlines" in (run["message"] or "")
        assert database.one(submit, (app_id,))["due_date"] == near.isoformat()


def test_grantee_cannot_reach_sources(client):
    from conftest import login
    login(client, "grantee")
    assert client.get("/sources").status_code == 403
