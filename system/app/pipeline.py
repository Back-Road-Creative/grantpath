"""Application pipeline engine: spec-driven transitions with condition
evaluators + operator-facing failure messages, checklist auto-generation.

Shortlisting an opportunity creates the application and its checklist in one
transaction (the obligation->task auto-generation pattern from the parent
system): every checklist row is deterministic from the opportunity, the
source, and the grantee profile.
"""

from datetime import date, timedelta

from flask import g

from . import db as database
from . import matching, profiles, spec


def _required_checklist_done(application):
    return database.one(
        "SELECT 1 FROM checklist_items WHERE application_id=? AND required=1"
        " AND status='open' LIMIT 1", (application["id"],)) is None


def _award_recorded(application):
    return (application["award_amount"] is not None
            and application["award_date"] is not None)


_EVALUATORS = {
    "required_checklist_done": _required_checklist_done,
    "award_recorded": _award_recorded,
}


def failed_conditions(application, target, known=None):
    """Operator-facing messages for unmet conditions of one transition.

    `known` supplies condition results the caller has already worked out, so
    a screen offering several transitions at once — each re-asking the same
    question — pays for the answer once instead of once per target.
    """
    edge = (application["stage"], target)
    known = known or {}
    if target not in spec.APP_TRANSITIONS.get(application["stage"], []):
        return [f"Cannot move from"
                f" {spec.APP_STAGE_LABELS[application['stage']]} to"
                f" {spec.APP_STAGE_LABELS.get(target, target)}."]
    return [message for cond_id, message
            in spec.APP_TRANSITION_CONDITIONS[edge]
            if not (known[cond_id] if cond_id in known
                    else _EVALUATORS[cond_id](application))]


def advance(application, target, extra_fields=None):
    """Move one edge. Returns (ok, messages). Audit-logged on success."""
    failures = failed_conditions(application, target)
    if failures:
        return False, failures
    fields = dict(extra_fields or {})
    fields["stage"] = target
    if target == "submitted" and not application["submit_date"]:
        fields.setdefault("submit_date", database.today())
    if target == "declined":
        fields.setdefault("declined_date", database.today())
    database.update_row(
        "applications", application["id"], fields,
        application_id=application["id"], audit_action="stage_change",
        summary=(f"application #{application['id']}:"
                 f" {spec.APP_STAGE_LABELS[application['stage']]} ->"
                 f" {spec.APP_STAGE_LABELS[target]}"))
    return True, []


def shortlist(client_id, opportunity_id):
    """Create the application + its auto-generated checklist atomically.

    Returns (application_id, error). The fit score is snapshotted so the
    sit-down ranking that justified the shortlist stays on record."""
    if database.one("SELECT 1 FROM applications WHERE client_id=? AND"
                    " opportunity_id=?", (client_id, opportunity_id)):
        return None, "Already shortlisted for this client."
    opp = database.one(
        "SELECT o.*, s.source_key FROM opportunities o JOIN sources s ON"
        " s.id=o.source_id WHERE o.id=?", (opportunity_id,))
    if opp is None:
        return None, "Unknown opportunity."
    profile = profiles.load(client_id)
    eligible = {r["org_type"] for r in database.query(
        "SELECT org_type FROM opportunity_org_types WHERE opportunity_id=?",
        (opportunity_id,))}
    fit, _ = matching.score(profile, opp, eligible)
    with database.transaction():
        app_id = database.insert(
            "applications",
            {"client_id": client_id, "opportunity_id": opportunity_id,
             "fit_score": fit},
            audit_action=None)
        # Audited here rather than by insert(): the application_id the entry
        # carries is the row's own id, which only exists once the insert has
        # run. Writing the finished entry beats writing one and amending it.
        database.audit("create", "applications", app_id, application_id=app_id,
                       summary=f"{profile['client_code']}: shortlisted"
                               f" '{opp['title']}' (fit {fit})")
        generate_checklist(app_id, opp, profile)
    return app_id, None


_TEMPLATE_BY_TITLE = {e["title"]: e for e in spec.CHECKLIST_TEMPLATE}


def _due_for(entry, close_date, floor):
    """The due date the generator produces for one template entry: used to generate it, to
    recognize a still-generated one (rebuild from the close_date it was built from), and to judge
    whether a stored one has gone optimistic (rebuild from the deadline in force now)."""
    if not close_date:
        return None
    return max(date.fromisoformat(close_date)
               - timedelta(days=entry["days_before"]), floor).isoformat()


def _item_basis(item):
    """(template entry, generation floor) for a stored row. created_at is UTC where the generator
    floored on the local date, so west of UTC the floor can land a day late — which fails safe both
    ways: a generated row then reads as hand-adjusted (flagged, never rewritten), a stale one as
    current (no false alarm)."""
    return (_TEMPLATE_BY_TITLE.get(item["title"]),
            date.fromisoformat(item["created_at"][:10]))


def stale_due_items(checklist, close_date):
    """Ids of rows due later than the deadline now in force allows — the one direction that
    misleads (an item shown as due next week that the deadline says was due yesterday); merely
    early is fine. Derived at render time, so it needs no marker column and covers both what
    reconcile_due_dates() deliberately leaves alone and every checklist built before it existed."""
    stale = set()
    for item in checklist:
        entry, floor = _item_basis(item)
        if entry is None or not item["due_date"]:
            continue
        expected = _due_for(entry, close_date, floor)
        if expected is not None and item["due_date"] > expected:
            stale.add(item["id"])
    return stale


def opportunity_alert(application):
    """Why an application still being worked can no longer be worked, or None.

    Never touches the stage — dropping an application is the consultant's call, and an auto-decline
    would be the sync making it. 'Closed' and 'vanished' are one stored state: close_vanished()
    marks a disappeared item status='closed', exactly as the connector marks one the funder closed,
    and the row is never deleted. last_seen is the only evidence of which, so it is reported rather
    than guessed from."""
    if (application["stage"] not in spec.LIVE_STAGES
            or application["opp_status"] in spec.OPP_OPEN_STATUSES):
        return None
    return (f"the catalog now lists it as"
            f" {spec.OPP_STATUS_LABELS[application['opp_status']]}, and the"
            f" last sync that saw it ran {application['opp_last_seen'][:10]}")


def reconcile_due_dates(shifts):
    """Re-derive checklist due dates after a sync moved a deadline. `shifts` is [(opportunity_id,
    old_close, new_close), ...]; returns how many moved.

    Narrow on purpose: a row moves only if it is still open *and* machine-derived — its
    due_date_source is 'derived' (exact), or, for rows predating that column, NULL and still equal
    to what the generator produced from the *old* close_date (the legacy fallback). A 'manual' row
    is never touched; the rest is left alone and surfaced by stale_due_items() instead, since
    silently rewriting a date a human chose is its own failure mode. Every application touched is
    audited whether or not anything moved, and each moved row carries its own old -> new entry from
    update_row(), so no due date changes without a trace.

    Runs after the sync's write transaction has committed, reaches no network, and gives each
    application its own short transaction — the exclusive lock the sweep takes is never extended."""
    collapsed = {}
    for opp_id, old_close, new_close in shifts:
        # Two writes to one row in a run (shallow sweep, then detail) are one
        # move: keep the close_date the checklist was actually built from.
        collapsed[opp_id] = (collapsed.get(opp_id, (old_close,))[0], new_close)
    marks = ",".join("?" * len(spec.LIVE_STAGES))
    moved = 0
    # One read for the run, keyed the cheap way round: a full sweep moves thousands of deadlines
    # where the applications being worked are tens, and an IN-list over the former would blow
    # SQLite's bind-parameter ceiling the way the sweep's own seen-set would.
    for application in database.query(
            f"SELECT * FROM applications WHERE stage IN ({marks})",  # noqa: S608
            spec.LIVE_STAGES):
        shift = collapsed.get(application["opportunity_id"])
        if shift is None or shift[0] == shift[1]:
            continue
        moved += _reapply_deadline(application, *shift)
    return moved


def _movable(item, entry, floor, old_close):
    """Whether reconcile may move (or clear) a row's due date — i.e. the row is
    machine-derived, not hand-adjusted. `due_date_source = 'derived'` says so
    exactly. A row created before migration 004 added the column (source NULL)
    falls back to the old proof: its stored due date still equals what the
    generator produced from the old close_date. So new rows are exact, existing
    checklists keep reconciling, and a 'manual' row is never touched."""
    source = item["due_date_source"]
    return (source == "derived"
            or (source is None
                and item["due_date"] == _due_for(entry, old_close, floor)))


def _reapply_deadline(application, old_close, new_close):
    app_id = application["id"]
    items = database.query(
        "SELECT * FROM checklist_items WHERE application_id=?", (app_id,))
    today, moved = date.today(), 0
    with database.transaction():
        for item in items:
            entry, floor = _item_basis(item)
            if entry is None or item["status"] != "open":
                continue  # no template match, or done/na: flag it, never move it
            if not _movable(item, entry, floor, old_close):
                continue  # hand-adjusted ('manual'): flag it, never move it
            due = _due_for(entry, new_close, today)
            if due == item["due_date"]:
                continue
            database.update_row(
                "checklist_items", item["id"], {"due_date": due}, old=item,
                application_id=app_id,
                summary=f"checklist '{item['title']}': due date follows the"
                        " moved deadline")
            moved += 1
        database.audit(
            "update", "applications", app_id, application_id=app_id,
            summary=f"opportunity deadline moved {old_close or '—'} ->"
                    f" {new_close or '—'}: {moved} checklist due date(s)"
                    f" recomputed, {len(items) - moved} left for review")
    return moved


def generate_checklist(app_id, opp, profile):
    """Deterministic checklist from the template x this opportunity."""
    today = date.today()
    created = 0
    for entry in spec.CHECKLIST_TEMPLATE:
        if entry.get("federal_only") and opp["source_key"] != "grants_gov":
            continue
        due = _due_for(entry, opp["close_date"], today)
        status = "open"
        cert = entry.get("auto_done_cert")
        if cert and cert in (profile.get("certifications") or []):
            status = "done"  # the profile already proves this item
        database.insert(
            "checklist_items",
            {"application_id": app_id, "title": entry["title"],
             "kind": entry["kind"], "required": int(entry["required"]),
             "due_date": due, "status": status, "due_date_source": "derived",
             # Stable link to the template row (doc-bearing entries only); the
             # title a rename would break stays only for display.
             "template_key": entry.get("key")},
            application_id=app_id,
            summary=f"checklist item auto-created: {entry['title']}")
        created += 1
    return created


def set_checklist_status(item_id, status, application):
    if status not in spec.CHECKLIST_STATUSES:
        return False
    item = database.one(
        "SELECT * FROM checklist_items WHERE id=? AND application_id=?",
        (item_id, application["id"]))
    if item is None:
        return False
    database.update_row(
        "checklist_items", item_id, {"status": status},
        application_id=application["id"],
        summary=f"checklist '{item['title']}' -> {status}")
    return True


def application_or_none(app_id):
    return database.one(
        "SELECT a.*, o.title opp_title, o.close_date, o.funder_name,"
        " o.amount_floor, o.amount_ceiling, o.raw_url, o.source_id,"
        " o.status opp_status, o.last_seen opp_last_seen,"
        " c.client_name, c.client_code, c.id client_id_"
        " FROM applications a JOIN opportunities o ON o.id=a.opportunity_id"
        " JOIN clients c ON c.id=a.client_id WHERE a.id=?", (app_id,))


def actor_display():
    user = g.get("user")
    return user["display_name"] if user else "system"
