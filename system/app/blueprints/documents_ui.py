"""Generated-documents UI: generate (one type or the whole packet), view
(escaped Markdown), download, mark-reviewed, staleness + one-click
regenerate. Documents belong to an application and follow its scoping.

AI-assisted provenance is durable: is_draft clears the moment a human reviews
the text, so _is_stale reads generated_documents.provenance instead. Rows
created before migration 004 have provenance NULL; for those we fall back to
the old signal — documents.generate() still suffixes its generate-audit
summary with `AI_ASSIST_MARK` ([DRAFT]) for an AI-assisted body — so their
status is still detected without depending on parsing the summary going
forward.
"""

import html

from flask import Blueprint, Response, abort, flash, g, redirect, \
    render_template, request, url_for

from markdown import markdown

from .. import assist
from .. import db as database
from .. import documents, profiles, scope, spec
from ..auth import require_roles

bp = Blueprint("documents", __name__)

AI_ASSIST_MARK = "[DRAFT]"


def _document_or_404(app_id, doc_id):
    row = database.one(
        "SELECT * FROM generated_documents WHERE id=? AND application_id=?",
        (doc_id, app_id))
    if row is None:
        abort(404)
    return row


def _sources(application):
    """The inputs every generator reads, loaded once per request."""
    return (profiles.load(application["client_id_"]),
            database.one("SELECT * FROM opportunities WHERE id=?",
                         (application["opportunity_id"],)))


def _ai_assisted(doc_id):
    """Whether this document was produced as an AI draft. Reads the permanent
    `provenance` column; a pre-004 row (provenance NULL) falls back to the old
    proof — the generate-audit summary carried the [DRAFT] marker."""
    doc = database.one(
        "SELECT provenance FROM generated_documents WHERE id=?", (doc_id,))
    if doc is not None and doc["provenance"] is not None:
        return doc["provenance"] == "ai_assisted"
    return database.one(
        "SELECT 1 FROM audit_log WHERE entity_type='generated_documents' AND"
        " entity_id=? AND action='generate' AND summary LIKE ?",
        (doc_id, f"%{AI_ASSIST_MARK}")) is not None


def _is_stale(doc, profile, opp, application):
    """True when regenerating this document now would say something else.

    Content, never clocks: every sweep writes `last_seen` on every
    opportunity it sees and db.update_row stamps `updated_at` with it, so
    both opportunity timestamps move on records nothing changed about and a
    timestamp test would banner nearly everything after any sync. Generators
    are pure over (profile, opportunity, application), so re-running one and
    diffing the text has no false positives or negatives. Machine-written
    bodies can never match a generator, so they are excluded, not bannered.
    """
    if doc["is_draft"] or _ai_assisted(doc["id"]):
        return False
    return documents.GENERATORS[doc["doc_type"]](
        profile, opp, application) != doc["body_md"]


def _auto_complete_checklist(app_id, doc_type, reason):
    """Tick the checklist items this document type satisfies. Returns titles.

    One-way and idempotent: only an item still 'open' is touched, so a repeat
    generate is a no-op, an already-'done' item collects no duplicate audit
    noise, and a human's 'na' is never overridden or reopened. Every flip
    goes through db.update_row: audited, attributed, with old -> new status.
    """
    marked = []
    for entry in spec.CHECKLIST_TEMPLATE:
        if entry.get("doc_type") != doc_type:
            continue
        # Match by the stable template_key so a renamed title still links.
        # A pre-004 row (template_key NULL) falls back to the old title match.
        item = database.one(
            "SELECT id FROM checklist_items WHERE application_id=? AND"
            " (template_key=? OR (template_key IS NULL AND title=?))"
            " AND status='open'", (app_id, entry["key"], entry["title"]))
        if item is None:
            continue
        database.update_row(
            "checklist_items", item["id"], {"status": "done"},
            application_id=app_id,
            summary=f"checklist '{entry['title']}' -> done automatically"
                    f" ({reason})")
        marked.append(entry["title"])
    return marked


def _checklist_note(marked):
    return f" Checklist done: {'; '.join(marked)}." if marked else ""


@bp.route("/applications/<int:app_id>/documents/generate", methods=("POST",))
@require_roles("consultant")
def generate(app_id):
    application = scope.application_or_404(app_id)
    doc_type = request.form.get("doc_type") or ""
    if doc_type not in spec.GEN_DOC_TYPE_KEYS:
        flash("Unknown document type.", "error")
        return redirect(url_for("applications.application_detail",
                                app_id=app_id))
    profile, opp = _sources(application)
    with database.transaction():
        doc_id = documents.generate(doc_type, profile, opp, application,
                                    created_by=g.user["id"])
        marked = _auto_complete_checklist(app_id, doc_type,
                                          "document generated")
    flash("Document generated from the data already entered — [ADD: …] marks"
          " what still needs you." + _checklist_note(marked), "ok")
    return redirect(url_for("documents.view_document", app_id=app_id,
                            doc_id=doc_id))


@bp.route("/applications/<int:app_id>/documents/packet", methods=("POST",))
@require_roles("consultant")
def generate_packet(app_id):
    """Every document type in one click over a single profile/opportunity
    load. Re-running writes only what is missing or has gone stale."""
    application = scope.application_or_404(app_id)
    profile, opp = _sources(application)
    made, current, marked = [], 0, []
    with database.transaction():
        for doc_type in spec.GEN_DOC_TYPE_KEYS:
            latest = database.one(
                "SELECT body_md FROM generated_documents WHERE"
                " application_id=? AND doc_type=? ORDER BY id DESC LIMIT 1",
                (app_id, doc_type))
            fresh = documents.GENERATORS[doc_type](profile, opp, application)
            if latest is not None and latest["body_md"] == fresh:
                current += 1
                continue
            documents.generate(doc_type, profile, opp, application,
                               created_by=g.user["id"], body_md=fresh)
            made.append(spec.OPTION_LABELS[doc_type])
            marked += _auto_complete_checklist(app_id, doc_type,
                                               "packet generated")
    flash(f"Packet: {len(made)} document(s) generated"
          + (f" ({', '.join(made)})" if made else "")
          + (f", {current} already current" if current else "") + "."
          + _checklist_note(marked), "ok")
    return redirect(url_for("applications.application_detail", app_id=app_id))


@bp.route("/applications/<int:app_id>/documents/<int:doc_id>")
def view_document(app_id, doc_id):
    application = scope.application_or_404(app_id)
    doc = _document_or_404(app_id, doc_id)
    profile, opp = _sources(application)
    # Escape first, then render Markdown: embedded HTML (upstream synopsis,
    # AI draft text) displays literally and never executes.
    body_html = markdown(html.escape(doc["body_md"]), extensions=["tables"])
    return render_template("document_view.html", doc=doc, app_id=app_id,
                           body_html=body_html,
                           assist_on=assist.available(),
                           assist_request=assist.latest_request(app_id, doc["doc_type"]),
                           stale=_is_stale(doc, profile, opp, application))


@bp.route("/applications/<int:app_id>/documents/<int:doc_id>/assist",
          methods=("POST",))
@require_roles("consultant")
def request_assist(app_id, doc_id):
    """Queue an AI draft of this document's type — same consultant gate as
    generating one, since a client-grantee reads their own records and never
    writes to them. Only records the ask; `flask assist --pending` shells out.
    available() gates this too, so with the flag off there is no button, a
    hand-posted form is refused, and nothing is queued."""
    application = scope.application_or_404(app_id)
    doc = _document_or_404(app_id, doc_id)
    if not assist.available():
        flash("AI assist is off on this install. It is optional — every"
              " document generates fully without it.", "error")
    else:
        _, created = assist.enqueue(application, doc["doc_type"], g.user["id"])
        flash("AI draft queued. The next `flask assist --pending` run writes"
              " it, and it arrives as a DRAFT for you to review." if created
              else "A draft of this type is already queued.", "ok")
    return redirect(url_for("documents.view_document", app_id=app_id,
                            doc_id=doc_id))


@bp.route("/applications/<int:app_id>/documents/<int:doc_id>/download")
def download_document(app_id, doc_id):
    scope.application_or_404(app_id)
    doc = _document_or_404(app_id, doc_id)
    database.audit("export", "generated_documents", doc_id,
                   application_id=app_id,
                   summary=f"document downloaded: {doc['title'][:120]}")
    filename = f"{doc['doc_type']}-{app_id}-{doc_id}.md"
    return Response(doc["body_md"], mimetype="text/markdown", headers={
        "Content-Disposition": f"attachment; filename={filename}"})


@bp.route("/applications/<int:app_id>/documents/<int:doc_id>/reviewed",
          methods=("POST",))
@require_roles("consultant")
def mark_reviewed(app_id, doc_id):
    scope.application_or_404(app_id)
    doc = _document_or_404(app_id, doc_id)
    if doc["is_draft"]:
        with database.transaction():
            database.update_row(
                "generated_documents", doc_id, {"is_draft": 0},
                application_id=app_id,
                summary=f"draft reviewed and accepted: {doc['title'][:120]}")
            marked = _auto_complete_checklist(app_id, doc["doc_type"],
                                              "draft reviewed")
        flash("Draft marked reviewed." + _checklist_note(marked), "ok")
    return redirect(url_for("documents.view_document", app_id=app_id,
                            doc_id=doc_id))
