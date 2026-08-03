"""AI assist: flag-gated, CLI-only, drafts land as DRAFT, never required.
The claude CLI is always mocked — no model calls in tests."""

import subprocess

import pytest

from app import assist
from app import db as database
from app import spec

from conftest import login, post
from test_pipeline import _shortlist


class FakeCompleted:
    def __init__(self, stdout="", returncode=0):
        self.stdout = stdout
        self.returncode = returncode


def run_cli(app, *args):
    return app.test_cli_runner().invoke(args=["assist", *args])


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("GRANTPATH_AI_ASSIST", raising=False)
    assert assist.available() is False


def test_flag_alone_is_not_enough(monkeypatch):
    monkeypatch.setenv("GRANTPATH_AI_ASSIST", "1")
    monkeypatch.setattr(assist.shutil, "which", lambda name: None)
    assert assist.available() is False


def test_draft_lands_as_draft_document(app, client, monkeypatch):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    monkeypatch.setenv("GRANTPATH_AI_ASSIST", "1")
    monkeypatch.setattr(assist.shutil, "which", lambda name: "/usr/bin/claude")

    captured = {}

    def fake_runner(cmd, **kwargs):
        captured["cmd"] = cmd
        return FakeCompleted(stdout="# Drafted LOI\n[ADD: project detail]")

    with app.app_context():
        doc_id = assist.draft(application["id"], "loi", runner=fake_runner)
        row = database.one("SELECT * FROM generated_documents WHERE id=?",
                           (doc_id,))
    assert captured["cmd"][:2] == ["claude", "-p"]
    prompt = captured["cmd"][2]
    assert "Riverbend Food Alliance" in prompt
    assert "invent" in prompt  # the no-invented-facts instruction
    assert row["is_draft"] == 1
    assert row["body_md"].startswith("# Drafted LOI")


def test_draft_unavailable_when_off(app, client, monkeypatch):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    monkeypatch.delenv("GRANTPATH_AI_ASSIST", raising=False)
    with app.app_context():
        with pytest.raises(assist.AssistUnavailable,
                           match="works fully without it"):
            assist.draft(application["id"], "loi")


def test_cli_failure_raises_not_saves(app, client, monkeypatch):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    monkeypatch.setenv("GRANTPATH_AI_ASSIST", "1")
    monkeypatch.setattr(assist.shutil, "which", lambda name: "/usr/bin/claude")

    def failing_runner(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, assist.TIMEOUT_SECONDS)

    with app.app_context():
        with pytest.raises(assist.AssistUnavailable):
            assist.draft(application["id"], "loi", runner=failing_runner)
        assert database.one("SELECT COUNT(*) n FROM generated_documents")["n"] == 0


def test_empty_output_rejected(app, client, monkeypatch):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    monkeypatch.setenv("GRANTPATH_AI_ASSIST", "1")
    monkeypatch.setattr(assist.shutil, "which", lambda name: "/usr/bin/claude")
    with app.app_context():
        with pytest.raises(assist.AssistUnavailable, match="no draft"):
            assist.draft(application["id"], "loi",
                         runner=lambda cmd, **kw: FakeCompleted(stdout=""))


def _on(monkeypatch):
    monkeypatch.setenv("GRANTPATH_AI_ASSIST", "1")
    monkeypatch.setattr(assist.shutil, "which", lambda name: "/usr/bin/claude")


def _requests(app, app_id):
    with app.app_context():
        return database.query("SELECT * FROM assist_requests WHERE"
                              " application_id=? ORDER BY id", (app_id,))


def _queue(app, application, doc_type):
    with app.app_context():
        return assist.enqueue(application, doc_type)


def _runner(cmd, **kwargs):
    """Stub CLI: a loi prompt fails, anything else drafts."""
    if "grant loi on behalf" in cmd[2]:
        raise OSError("claude: command not found")
    return FakeCompleted(stdout="# Queued draft\n[ADD: project detail]")


def test_queue_coalesces_drains_and_isolates_a_failed_item(app, client,
                                                           monkeypatch):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    first, created = _queue(app, application, "loi")
    # A repeat click joins the live request; another type is its own.
    assert created and _queue(app, application, "loi") == (first, False)
    assert _queue(app, application, "boilerplate")[1] is True
    _on(monkeypatch)
    with app.app_context():
        assert assist.drain(runner=_runner) == (1, 1)  # one bad row, not the run
        assert assist.drain(runner=_runner) == (0, 0)  # cron tick, empty queue
        rows = {r["doc_type"]: r for r in database.query(
            "SELECT * FROM assist_requests ORDER BY id")}
        doc = database.one("SELECT * FROM generated_documents WHERE id=?",
                           (rows["boilerplate"]["document_id"],))
    assert doc["is_draft"] == 1  # a queued draft never arrives un-flagged
    assert rows["boilerplate"]["status"] == "done"
    assert rows["loi"]["status"] == "failed" and rows["loi"]["document_id"] is None
    assert "command not found" in rows["loi"]["error"]  # operator sees why
    assert _queue(app, application, "loi")[1] is True  # closed, so re-queueable


def test_flag_off_never_drains_and_a_claim_is_not_taken_twice(app, client,
                                                              monkeypatch):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    request_id, _ = _queue(app, application, "loi")
    monkeypatch.delenv("GRANTPATH_AI_ASSIST", raising=False)
    with app.app_context():
        with pytest.raises(assist.AssistUnavailable, match="not drained"):
            assist.drain(runner=_runner)
        assert _requests(app, application["id"])[0]["status"] == "pending"
        # One conditional UPDATE, so the second drainer to reach a row loses
        # it and skips — what makes --pending cron-safe.
        _on(monkeypatch)
        old = "0001-01-01T00:00:00Z"   # a cutoff nothing is stale against
        assert assist._claim(request_id, old) is True
        assert assist._claim(request_id, old) is False
        assert assist.drain(runner=_runner) == (0, 0)


def test_request_button_is_gated_by_the_flag_and_the_role(app, client,
                                                          monkeypatch):
    login(client, "consultant")
    _, _, application, _ = _shortlist(app, client)
    app_id = application["id"]
    post(client, f"/applications/{app_id}/documents/generate", {"doc_type": "loi"})
    with app.app_context():
        doc_id = database.one("SELECT id FROM generated_documents")["id"]
    url = f"/applications/{app_id}/documents/{doc_id}"
    page = lambda u: client.get(u).get_data(as_text=True)  # noqa: E731
    ask = lambda: post(client, f"{url}/assist", {}, follow_redirects=True)  # noqa: E731
    # Flag off: no button, and a hand-posted form queues nothing.
    assert "Request an AI draft" not in page(url)
    assert "AI assist is off on this install" in ask().get_data(as_text=True)
    assert _requests(app, app_id) == []
    _on(monkeypatch)   # flag on: the button appears and one click queues one
    assert "Request an AI draft" in page(url)
    assert "AI draft queued" in ask().get_data(as_text=True)
    assert [r["requested_by"] is not None for r in _requests(app, app_id)] == [True]
    assert "AI draft queued" in page(url)  # the screen says so afterwards too
    client.get("/logout")   # a grantee reads but cannot spend model quota
    login(client, "grantee")
    assert post(client, f"{url}/assist", {}).status_code == 403


def test_assist_cli_drafts_several_types_and_all(app, monkeypatch):
    """One invocation drafts each named type; --all covers every type."""
    calls = []
    monkeypatch.setattr(assist, "draft",
                        lambda app_id, dt: calls.append((app_id, dt))
                        or len(calls))
    out = run_cli(app, "7", "loi", "boilerplate")
    assert out.exit_code == 0, out.output
    assert calls == [(7, "loi"), (7, "boilerplate")]
    assert out.output.count("DRAFT document #") == 2
    calls.clear()
    assert run_cli(app, "7", "--all").exit_code == 0
    assert [dt for _, dt in calls] == list(spec.GEN_DOC_TYPE_KEYS)


def test_assist_cli_limit_overrides_the_batch_cap(app, monkeypatch):
    """--limit is passed to the drain, overriding the QUEUE_BATCH default."""
    seen = {}
    monkeypatch.setattr(
        assist, "drain",
        lambda limit=assist.QUEUE_BATCH: seen.update(limit=limit) or (0, 0))
    assert run_cli(app, "--pending").exit_code == 0
    assert seen["limit"] == assist.QUEUE_BATCH  # default is the batch cap
    assert run_cli(app, "--pending", "--limit", "3").exit_code == 0
    assert seen["limit"] == 3


def test_assist_cli_pending_rejects_a_stray_positional(app, monkeypatch):
    """`flask assist 5 --pending` once dropped the 5 and drained anyway; now it
    fails loudly instead of looking like a targeted draft."""
    called = []
    monkeypatch.setattr(assist, "drain", lambda **kw: called.append(kw))
    out = run_cli(app, "5", "--pending")
    assert out.exit_code != 0 and "takes no APP_ID" in out.output
    assert called == []  # the guard fires before any draining
