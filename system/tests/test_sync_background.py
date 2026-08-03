"""Background sync: dispatch off the request thread, the running-row lock, the
stale-run reaper, and the CLI's exit code.

No network, and no thread outlives a test — every dispatch goes through the
injectable app.config['SYNC_SPAWN'] hook that catalog._dispatch *requires*
under TESTING for exactly that reason.
"""

import os
import socket
import threading

from app import catalog
from app import db as database
from app import grants_gov

from conftest import login, post
from test_connector import _no_sleep, make_fetcher


def _source_id(app):
    with app.app_context():
        return database.one("SELECT id FROM sources WHERE source_key=?",
                            (grants_gov.SOURCE_KEY,))["id"]


def _run(run_id):
    return database.one("SELECT * FROM sync_runs WHERE id=?", (run_id,))


def _stub_run(source_id, started_at, owner_pid=None, owner_host=None):
    return database.insert("sync_runs", {"source_id": source_id,
                                         "started_at": started_at,
                                         "owner_pid": owner_pid,
                                         "owner_host": owner_host},
                           audit_action=None)


def _dead_pid(pid, sig):
    """Stand in for os.kill: the target process no longer exists."""
    raise ProcessLookupError(pid)


def test_post_starts_a_background_run_and_refuses_a_second(app, client,
                                                           monkeypatch):
    """The button hands the sweep off and returns; a double-click gets one
    run, not two. Any real fetch here is the bug this test exists to catch."""
    def boom(endpoint, payload):
        raise AssertionError(f"unexpected network call: {endpoint}")

    monkeypatch.setattr(grants_gov, "http_fetch", boom)
    pending = []
    app.config["SYNC_SPAWN"] = pending.append  # hold the worker, run nothing
    login(client, "consultant")
    url = f"/sources/{_source_id(app)}/sync"
    assert post(client, url, {}).status_code == 302  # before any sweeping
    page = post(client, url, {}, follow_redirects=True).get_data(as_text=True)
    assert "already running" in page and len(pending) == 1
    assert 'http-equiv="refresh"' in page  # ...and the page polls itself
    with app.app_context():
        assert database.one("SELECT COUNT(*) n FROM sync_runs")["n"] == 1
        row = database.one("SELECT * FROM sync_runs")
        assert row["status"] == "running" and row["finished_at"] is None


def test_quick_sync_button_hands_off_a_narrowed_run(app, client, monkeypatch):
    """The Sources page carries a Quick sync button, and its POST starts a run
    with full_sweep=False — the interlock that stops a date-filtered result set
    reading as evidence that what is absent from it has closed. Any real fetch
    here is the bug this test exists to catch."""
    def boom(endpoint, payload):
        raise AssertionError(f"unexpected network call: {endpoint}")

    monkeypatch.setattr(grants_gov, "http_fetch", boom)
    pending = []
    app.config["SYNC_SPAWN"] = pending.append  # hold the worker, run nothing
    with app.app_context():  # a last successful sync to narrow the sweep from
        database.execute("UPDATE sources SET last_sync_at=? WHERE source_key=?",
                         (database.now(), grants_gov.SOURCE_KEY))
    login(client, "consultant")
    assert "Quick sync" in client.get("/sources").get_data(as_text=True)
    assert post(client, "/sources/quick-sync", {}).status_code == 302
    assert len(pending) == 1  # handed off, nothing ran
    with app.app_context():
        row = database.one("SELECT * FROM sync_runs WHERE status='running'"
                           " ORDER BY id DESC")
        assert row["full_sweep"] == 0


def test_worker_sweeps_in_its_own_thread_and_connection(app):
    """The worker cannot borrow the request's `g`-cached connection — teardown
    closes it and sqlite3 is single-thread — so it pushes its own app context.
    Joined here, so nothing outlives the test."""
    def spawn(work):
        thread = threading.Thread(target=work)
        thread.start()
        thread.join(timeout=60)
        assert not thread.is_alive()

    app.config["SYNC_SPAWN"] = spawn
    with app.app_context():
        run_id, live = catalog.start_sync(app, fetcher=make_fetcher(),
                                          sleep=_no_sleep)
        assert live is None
        row = _run(run_id)
        assert row["status"] == "ok" and row["added"] == 5
        assert run_id not in catalog._live_runs  # ownership released


def test_reaper_abandons_a_stale_legacy_run_and_leaves_a_fresh_one_alone(app):
    """The age-cutoff fallback: a legacy row with no owner_pid (recorded before
    provenance existed) can't be probed, so it waits out SYNC_STALE_AFTER."""
    with app.app_context():
        sid = _source_id(app)
        stale = _stub_run(sid, "2020-01-01T00:00:00Z")  # legacy: owner_pid NULL
        fresh = _stub_run(sid, database.now())
        assert catalog.reap_stale_runs() == 1
        assert _run(stale)["status"] == "abandoned"  # a distinct status, not 'failed'
        assert "abandoned" in _run(stale)["message"]
        assert _run(stale)["finished_at"] is not None
        assert _run(fresh)["status"] == "running"  # a live sweep is untouched
        assert catalog.claim_run()[0] is None      # ...and still holds the lock
        database.update_row("sync_runs", fresh, {"status": "ok"},
                            audit_action=None)
        assert catalog.claim_run()[0] is not None  # released once it finishes


def test_reaper_abandons_a_same_host_dead_pid_run_immediately(app, monkeypatch):
    """The precise reap the provenance columns buy: a run this host started
    whose process is gone is abandoned at once — no wait for the 4h cutoff,
    even though it started seconds ago. This is what unblocks the Sync button
    after a killed dev server."""
    monkeypatch.setattr(catalog.os, "kill", _dead_pid)
    with app.app_context():
        sid = _source_id(app)
        run = _stub_run(sid, database.now(), owner_pid=424242,
                        owner_host=socket.gethostname())
        assert catalog.reap_stale_runs() == 1  # recent, but its pid is gone
        assert _run(run)["status"] == "abandoned"
        assert catalog.claim_run()[0] is not None  # lock freed at once


def test_reaper_waits_out_the_cutoff_for_another_host(app, monkeypatch):
    """A run owned by a different host can't be probed with a local pid, so the
    reaper never touches it until the age cutoff, no matter what os.kill says."""
    monkeypatch.setattr(catalog.os, "kill", _dead_pid)  # never consulted here
    with app.app_context():
        sid = _source_id(app)
        run = _stub_run(sid, database.now(), owner_pid=os.getpid(),
                        owner_host="some-other-host")
        assert catalog.reap_stale_runs() == 0        # recent + cross-host: left
        assert _run(run)["status"] == "running"
        database.update_row("sync_runs", run, {"started_at": "2020-01-01T00:00:00Z"},
                            audit_action=None)
        assert catalog.reap_stale_runs() == 1        # only once it ages out
        assert _run(run)["status"] == "abandoned"


def test_claim_run_records_owner_pid_and_host(app):
    """Provenance is stamped at claim time, so the reaper can prove whose a
    stranded 'running' row was."""
    with app.app_context():
        run_id, live = catalog.claim_run()
        assert live is None
        assert _run(run_id)["owner_pid"] == os.getpid()
        assert _run(run_id)["owner_host"] == socket.gethostname()


def test_reaper_never_touches_a_run_live_in_this_process(app):
    """The reaper must not shoot the background worker: a run this process
    owns stays running even when the clock alone says it is ancient."""
    with app.app_context():
        live_id = _stub_run(_source_id(app), "2020-01-01T00:00:00Z")
        catalog._live_runs.add(live_id)
        try:
            assert catalog.reap_stale_runs(stale_after=-60) == 0
        finally:
            catalog._live_runs.discard(live_id)
        assert _run(live_id)["status"] == "running"


def test_cli_exit_code_tracks_the_run_status(app, monkeypatch):
    """cron reads the exit code, not the output: anything but a completed
    'ok' run is a failure, including a refusal by the running-row lock."""
    def boom(endpoint, payload):
        raise OSError("upstream down")

    monkeypatch.setattr(grants_gov, "http_fetch", boom)
    result = app.test_cli_runner().invoke(args=["sync"])
    assert result.exit_code == 1
    assert "failed:" in result.output and "OSError" in result.output

    with app.app_context():
        assert catalog.claim_run()[0] is not None
    result = app.test_cli_runner().invoke(args=["sync"])
    assert result.exit_code == 1 and "already running" in result.output

    monkeypatch.setattr(catalog, "run_sync", lambda *a, **k: {
        "status": "ok", "added": 5, "updated": 0, "closed": 0,
        "quarantined": 0, "message": None, "started_at": "now"})
    result = app.test_cli_runner().invoke(args=["sync"])
    assert result.exit_code == 0 and "ok: +5" in result.output


def test_cli_treats_an_abandoned_run_as_failure(app, monkeypatch):
    """cron must see non-zero for a reaped 'abandoned' run just as for 'failed':
    the exit gate is 'anything but ok', so a new status needs no special case."""
    monkeypatch.setattr(catalog, "run_sync", lambda *a, **k: {
        "status": "abandoned", "added": 0, "updated": 0, "closed": 0,
        "quarantined": 0, "message": "its process is gone", "started_at": "now"})
    result = app.test_cli_runner().invoke(args=["sync"])
    assert result.exit_code == 1 and "abandoned:" in result.output


def test_cli_quick_narrows_the_sweep_or_admits_it_cannot(app, monkeypatch):
    """`--quick` hands run_sync a date-filtered fetcher *and* full_sweep=False:
    the filter is the speed-up, the flag is what keeps a partial result set
    from being mistaken for evidence that everything else closed. With no
    successful sync to measure from, no bucket covers the gap — a narrow sweep
    would skip records, so it goes wide instead and says so."""
    reached, captured = [], {}
    monkeypatch.setattr(grants_gov, "http_fetch",
                        lambda endpoint, payload: reached.append(payload))
    monkeypatch.setattr(catalog, "run_sync", lambda source_key, **kwargs: (
        captured.update(kwargs) or {"status": "ok", "added": 0, "updated": 0,
                                    "closed": 0, "quarantined": 0,
                                    "message": None, "started_at": "now"}))

    result = app.test_cli_runner().invoke(args=["sync", "--quick"])
    assert result.exit_code == 0 and "sweeping fully instead" in result.output
    assert captured == {}  # never synced: nothing narrowed, nothing disarmed

    with app.app_context():
        database.execute("UPDATE sources SET last_sync_at=? WHERE source_key=?",
                         (database.now(), grants_gov.SOURCE_KEY))
    result = app.test_cli_runner().invoke(args=["sync", "--quick"])
    assert result.exit_code == 0 and captured["full_sweep"] is False
    captured["fetcher"]("search2", {"rows": 100})
    assert reached[0]["dateRange"] == "3"
