"""Application pipeline UI: shortlist, stages, checklist, award recording."""

from flask import Blueprint, flash, redirect, render_template, request, url_for

from .. import db as database
from .. import pipeline, scope, spec, validation
from ..auth import require_roles

bp = Blueprint("applications", __name__)

# Filters the matches screen understands. The Shortlist button posts to an
# action carrying them, so the round trip can put the operator back on the
# exact ranked list they were reading instead of an unfiltered one. Whitelisted
# rather than forwarded wholesale: only these ever reach url_for.
MATCH_FILTER_ARGS = ("min_score",)


def _matches_url(client_id, **extra):
    filters = {k: v for k, v in request.args.items() if k in MATCH_FILTER_ARGS}
    return url_for("clients.client_matches", client_id=client_id,
                   **filters, **extra)


@bp.route("/applications")
def list_applications():
    where, params = scope.visible_clients_clause()
    stage = request.args.get("stage") or ""
    if stage in spec.APP_STAGE_KEYS:
        where += " AND a.stage=?"
        params = (*params, stage)
    rows = database.query(
        "SELECT a.*, o.title opp_title, o.close_date, c.client_name,"
        " c.client_code, o.status opp_status, o.last_seen opp_last_seen"
        " FROM applications a JOIN opportunities o ON"
        " o.id=a.opportunity_id JOIN clients c ON c.id=a.client_id"
        f" WHERE {where} ORDER BY a.updated_at DESC LIMIT ?",
        (*params, spec.LIST_MAX_ROWS))
    # Both flags for the whole page on one extra read, not one per row.
    items, ids = {}, [r["id"] for r in rows]
    for item in (database.query("SELECT * FROM checklist_items WHERE application_id"
                                f" IN ({','.join('?' * len(ids))})", ids) if ids else []):
        items.setdefault(item["application_id"], []).append(item)
    stale = {r["id"] for r in rows if r["stage"] in spec.OPEN_STAGES
             and pipeline.stale_due_items(items.get(r["id"], []), r["close_date"])}
    shut = {r["id"] for r in rows if pipeline.opportunity_alert(r)}
    funnel_where, funnel_params = scope.visible_clients_clause()
    funnel = {k: 0 for k in spec.APP_STAGE_KEYS}
    for row in database.query(
            "SELECT a.stage, COUNT(*) n FROM applications a JOIN clients c ON"
            f" c.id=a.client_id WHERE {funnel_where} GROUP BY a.stage",
            funnel_params):
        funnel[row["stage"]] = row["n"]
    return render_template("applications.html", applications=rows,
                           funnel=funnel, stage_filter=stage, stale=stale,
                           shut=shut)


@bp.route("/applications/<int:app_id>")
def application_detail(app_id):
    application = scope.application_or_404(app_id)
    checklist = database.query(
        "SELECT * FROM checklist_items WHERE application_id=?"
        " ORDER BY required DESC, due_date IS NULL, due_date, id", (app_id,))
    documents = database.query(
        "SELECT * FROM generated_documents WHERE application_id=?"
        " ORDER BY id DESC", (app_id,))
    # The checklist gate is already answerable from the rows above, and every
    # offered transition asks it — so answer it once here instead of letting
    # each one re-query.
    known = {"required_checklist_done":
             all(i["status"] != "open" for i in checklist if i["required"])}
    transitions = [
        {"target": target,
         "label": spec.APP_STAGE_LABELS[target],
         "failures": pipeline.failed_conditions(application, target, known)}
        for target in spec.APP_TRANSITIONS.get(application["stage"], [])]
    feed = database.query(
        "SELECT a.*, u.display_name actor_name FROM audit_log a LEFT JOIN"
        " users u ON u.id=a.actor_id WHERE a.application_id=?"
        " ORDER BY a.id DESC LIMIT 50", (app_id,))
    stale_due = (pipeline.stale_due_items(checklist, application["close_date"])
                 if application["stage"] in spec.OPEN_STAGES else set())
    return render_template("application_detail.html",
                           application=application, checklist=checklist,
                           documents=documents, transitions=transitions,
                           feed=feed, stale_due=stale_due,
                           opp_alert=pipeline.opportunity_alert(application))


@bp.route("/clients/<int:client_id>/shortlist/<int:opp_id>", methods=("POST",))
@require_roles("consultant")
def shortlist(client_id, opp_id):
    scope.client_or_404(client_id)
    app_id, error = pipeline.shortlist(client_id, opp_id)
    if error:
        flash(error, "error")
        return redirect(_matches_url(client_id))
    # Back to the ranked list, filters intact, with the new application linked
    # from the banner: shortlisting is a sitting-with-the-client rhythm, and
    # jumping to the detail screen cost the operator their place every time.
    # (No flash here — the banner carries the message *and* the link.)
    return redirect(_matches_url(client_id, shortlisted=app_id))


@bp.route("/applications/<int:app_id>/advance", methods=("POST",))
@require_roles("consultant")
def advance(app_id):
    application = scope.application_or_404(app_id)
    target = request.form.get("target") or ""
    extra = {}
    if target == "awarded":
        amount = request.form.get("award_amount") or ""
        award_date = request.form.get("award_date") or ""
        try:
            extra["award_amount"] = float(amount)
            if extra["award_amount"] <= 0:
                raise ValueError
        except ValueError:
            flash("Award amount must be a positive number.", "error")
            return redirect(url_for("applications.application_detail",
                                    app_id=app_id))
        if validation.parse_date(award_date) is None:
            flash("Award date must be a valid date (YYYY-MM-DD).", "error")
            return redirect(url_for("applications.application_detail",
                                    app_id=app_id))
        extra["award_date"] = award_date
        # The award condition checks the row; stage the values first so the
        # transition sees them, then advance — atomically, so a blocked
        # transition rolls the award fields back too.
        try:
            with database.transaction():
                database.update_row("applications", app_id, extra,
                                    application_id=app_id,
                                    summary=f"application #{app_id}: award"
                                            " recorded")
                application = pipeline.application_or_none(app_id)
                ok, messages = pipeline.advance(application, target)
                if not ok:
                    raise _AdvanceBlocked(messages)
        except _AdvanceBlocked as blocked:
            for message in blocked.args[0]:
                flash(message, "error")
            return redirect(url_for("applications.application_detail",
                                    app_id=app_id))
        flash("Award recorded.", "ok")
        return redirect(url_for("applications.application_detail",
                                app_id=app_id))
    if target == "declined":
        reason = (request.form.get("decline_reason") or "").strip() or None
        extra["decline_reason"] = reason
    ok, messages = pipeline.advance(application, target, extra)
    for message in messages:
        flash(message, "error")
    if ok:
        flash(f"Moved to {spec.APP_STAGE_LABELS[target]}.", "ok")
    return redirect(url_for("applications.application_detail", app_id=app_id))


class _AdvanceBlocked(Exception):
    pass


@bp.route("/applications/<int:app_id>/checklist/<int:item_id>",
          methods=("POST",))
@require_roles("consultant")
def checklist_status(app_id, item_id):
    application = scope.application_or_404(app_id)
    if not pipeline.set_checklist_status(item_id,
                                         request.form.get("status") or "",
                                         application):
        flash("Invalid checklist update.", "error")
    return redirect(url_for("applications.application_detail", app_id=app_id))


@bp.route("/applications/<int:app_id>/notes", methods=("POST",))
@require_roles("consultant")
def notes(app_id):
    application = scope.application_or_404(app_id)
    text = (request.form.get("notes") or "").strip()[:8000] or None
    database.update_row("applications", app_id, {"notes": text},
                        application_id=app_id,
                        summary=f"application #{app_id}: notes updated")
    flash("Notes saved.", "ok")
    return redirect(url_for("applications.application_detail", app_id=app_id))
