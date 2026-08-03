"""Optional AI drafting assist — via the local `claude` CLI only.

Constraints (deliberate, load-bearing):
- Max-plan CLI (`claude -p`), never an API key, never a direct API client.
- Runs as a CLI action (`flask assist`), never inside a Flask request — a
  shell-out would block the worker and needs a logged-in CLI on the host.
- Feature-flagged off by default (GRANTPATH_AI_ASSIST=1 to enable) and never
  required: every document generates fine without it.
- Output lands as a DRAFT generated_documents row; the viewer banners it
  until a human marks it reviewed (upstream gate: nothing unreviewed leaves
  the system unmarked).
"""

import os
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone

from . import db as database
from . import documents, pipeline, profiles

TIMEOUT_SECONDS = 300
QUEUE_BATCH = 20  # requests one `--pending` run takes
STALE_CLAIM_SECONDS = 2 * TIMEOUT_SECONDS  # a live drainer is never robbed
# A request nobody holds: queued, or claimed before the cutoff by a drainer
# that then died — so nothing is stuck 'running' forever. SQL text, not a value.
_CLAIMABLE = "(status='pending' OR (status='running' AND updated_at<?))"


class AssistUnavailable(Exception):
    """Flag off, CLI missing, or the CLI call failed."""


def available():
    if os.environ.get("GRANTPATH_AI_ASSIST") != "1":
        return False
    return shutil.which("claude") is not None


def _prompt(profile, opp, doc_type):
    focus = ", ".join(profile["focus_areas"]) or "(not set)"
    return f"""Draft the narrative for a grant {doc_type} on behalf of this
organization. Use ONLY the facts below; where a fact is missing, write an
explicit [ADD: ...] placeholder instead of inventing anything. Plain
Markdown, no preamble.

Organization: {profile['client_name']}
Mission: {profile['mission'] or '(not set)'}
Focus areas: {focus}
Location: {profile['city'] or '?'}, {profile['state'] or '?'}
Geographies served: {', '.join(profile['geographies']) or '(not set)'}

Opportunity: {opp['title']}
Funder: {opp['funder_name']}
Synopsis: {(opp['synopsis'] or '(none)')[:2000]}
Amount range: {opp['amount_floor']} - {opp['amount_ceiling']}
Deadline: {opp['close_date'] or '(none posted)'}
"""


def draft(app_id, doc_type, runner=subprocess.run, created_by=None):
    """Generate one DRAFT document via `claude -p`. Returns the doc id."""
    if not available():
        raise AssistUnavailable(
            "AI assist is off. Enable with GRANTPATH_AI_ASSIST=1 and a"
            " logged-in `claude` CLI; the app works fully without it.")
    application = pipeline.application_or_none(app_id)
    if application is None:
        raise AssistUnavailable(f"no application #{app_id}")
    profile = profiles.load(application["client_id_"])
    opp = database.one("SELECT * FROM opportunities WHERE id=?",
                       (application["opportunity_id"],))
    try:
        result = runner(["claude", "-p", _prompt(profile, opp, doc_type)],
                        capture_output=True, text=True,
                        timeout=TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AssistUnavailable(f"claude CLI failed: {exc}") from exc
    body = (result.stdout or "").strip()
    if result.returncode != 0 or not body:
        raise AssistUnavailable(
            f"claude CLI exited {result.returncode} with no draft")
    return documents.generate(doc_type, profile, opp, application,
                              created_by=created_by, is_draft=True,
                              body_md=body)


# --- the request queue. A Flask request may not shell out, so the app records
# the ask and the `flask assist --pending` drainer does the work; available()
# still gates both ends, so queueing can never switch the feature on. ----------

def enqueue(application, doc_type, user_id=None):
    """Queue an AI draft request. Returns (request_id, created). Coalesced,
    never duplicated: a second click while one is live joins it rather than
    buying a second model call, and the partial unique index — not a
    read-then-write check — enforces that."""
    try:
        return database.insert(
            "assist_requests",
            {"application_id": application["id"], "doc_type": doc_type,
             "requested_by": user_id},
            application_id=application["id"],
            summary=f"AI draft requested: {doc_type}"), True
    except sqlite3.IntegrityError:
        return database.one(
            "SELECT id FROM assist_requests WHERE application_id=? AND"
            " doc_type=? AND status IN ('pending','running')",
            (application["id"], doc_type))["id"], False


def latest_request(app_id, doc_type):
    return database.one(
        "SELECT * FROM assist_requests WHERE application_id=? AND doc_type=?"
        " ORDER BY id DESC LIMIT 1", (app_id, doc_type))


def _claim(request_id, cutoff):
    """Own one request exclusively; False if another drainer already does. One
    conditional UPDATE under the write lock, so two racing drainers cannot both
    win — what makes --pending safe to cron beside itself."""
    with database.transaction():
        cursor = database.get_db().execute(
            f"UPDATE assist_requests SET status='running', updated_at=?"  # noqa: S608
            f" WHERE id=? AND {_CLAIMABLE}",
            (database.now(), request_id, cutoff))
    return cursor.rowcount == 1


def _finish(request, status, **fields):
    database.update_row(
        "assist_requests", request["id"], dict(fields, status=status),
        application_id=request["application_id"],
        summary=f"AI draft request #{request['id']} -> {status}")


def drain(limit=QUEUE_BATCH, runner=subprocess.run):
    """Work the queue the app's "Request an AI draft" button fills, returning
    (drafted, failed). Unattended, so items are isolated: a missing or broken
    CLI costs one row, not the queue, and every request ends 'done' with its
    document or 'failed' with the reason its document screen shows."""
    if not available():
        raise AssistUnavailable(
            "AI assist is off, so the queue is not drained. Enable with"
            " GRANTPATH_AI_ASSIST=1 and a logged-in `claude` CLI; queued"
            " requests simply wait.")
    cutoff = (datetime.now(timezone.utc) - timedelta(
        seconds=STALE_CLAIM_SECONDS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = database.query(
        f"SELECT * FROM assist_requests WHERE {_CLAIMABLE}"  # noqa: S608
        " ORDER BY id LIMIT ?", (cutoff, limit))
    drafted = failed = 0
    for row in rows:
        if not _claim(row["id"], cutoff):
            continue  # another drainer got there first
        try:
            doc_id = draft(row["application_id"], row["doc_type"],
                           runner=runner, created_by=row["requested_by"])
        except Exception as exc:  # deliberately broad: one bad row, not the run
            _finish(row, "failed", error=f"{type(exc).__name__}: {exc}"[:300])
            failed += 1
        else:
            _finish(row, "done", document_id=doc_id)
            drafted += 1
    return drafted, failed


def register_cli(app):
    import click

    from . import spec

    @app.cli.command("assist")
    @click.argument("app_id", type=int, required=False)
    @click.argument("doc_types", nargs=-1,
                    type=click.Choice(spec.GEN_DOC_TYPE_KEYS))
    @click.option("--all", "all_types", is_flag=True,
                  help="Draft every document type for APP_ID.")
    @click.option("--limit", type=click.IntRange(1), default=QUEUE_BATCH,
                  show_default=True,
                  help="Cap for one --pending run (overrides the batch).")
    @click.option("--pending", is_flag=True,
                  help="Drain the drafts requested from the app instead.")
    def assist_command(app_id, doc_types, all_types, limit, pending):
        """Draft DOC_TYPES (one or more, or --all) for application APP_ID via
        the local claude CLI, or with --pending drain the queue the app's
        request button fills."""
        try:
            if pending:
                # A stray APP_ID/DOC_TYPE beside --pending used to be dropped
                # on the floor; refuse it so the operator is never surprised.
                if app_id is not None or doc_types or all_types:
                    raise click.ClickException(
                        "--pending drains the whole queue and takes no APP_ID"
                        " or DOC_TYPE.")
                drafted, failed = drain(limit=limit)
                click.echo(f"Queue: {drafted} drafted, {failed} failed."
                           + (" Each failure is on its document screen."
                              if failed else ""))
                return
            if app_id is None:
                raise click.ClickException("Give an APP_ID, or --pending.")
            if all_types and doc_types:
                raise click.ClickException(
                    "Give explicit doc types or --all, not both.")
            types = (list(spec.GEN_DOC_TYPE_KEYS) if all_types
                     else list(doc_types) or ["loi"])
            for doc_type in types:
                doc_id = draft(app_id, doc_type)
                print(f"DRAFT document #{doc_id} created ({doc_type}) — review"
                      " it in the app.")
        except AssistUnavailable as exc:
            raise click.ClickException(str(exc)) from exc
