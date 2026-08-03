"""Reports: one row-builder per report -> in-app HTML / Markdown / CSV,
and the same rows again through `flask reports export-all` / `digest`.

Every export writes an audit row. Client users get R1-R4 scoped to their own
organization; R5 (source operations) is internal-only. The web download and
the CLI export share `csv_text`/`md_text`, so a file on disk is byte-for-byte
the file the browser would have downloaded.
"""

import csv
import io
from datetime import date, timedelta
from pathlib import Path

import click

from flask import Blueprint, Response, abort, g, render_template, request

from .. import csvout
from .. import db as database
from .. import matching, scope, spec

bp = Blueprint("reports", __name__)


def rows_r1():
    where, params = scope.visible_clients_clause()
    return [[r["client_code"], r["opp_title"], spec.APP_STAGE_LABELS[r["stage"]],
             r["fit_score"], r["close_date"], r["submit_date"],
             r["award_amount"]]
            for r in database.query(
                "SELECT a.*, o.title opp_title, o.close_date, c.client_code"
                " FROM applications a JOIN opportunities o ON"
                " o.id=a.opportunity_id JOIN clients c ON c.id=a.client_id"
                f" WHERE {where} ORDER BY c.client_code, o.close_date",
                params)]


def rows_r2(days=90):
    """The deadline calendar. `days` is the horizon: the report screen and
    every export use the posted 90, the cron digest narrows it."""
    where, params = scope.visible_clients_clause()
    today = database.today()
    # Same calendar arithmetic SQLite's date(?, '+90 days') did, derived from
    # the same `today` string — no round trip for a value the app already has.
    horizon = (date.fromisoformat(today) + timedelta(days=days)).isoformat()
    rows = [[r["due_date"], "Checklist", r["client_code"], r["title"],
             r["opp_title"]]
            for r in database.query(
                "SELECT i.due_date, i.title, o.title opp_title, c.client_code"
                " FROM checklist_items i JOIN applications a ON"
                " a.id=i.application_id JOIN opportunities o ON"
                " o.id=a.opportunity_id JOIN clients c ON c.id=a.client_id"
                f" WHERE {where} AND i.status='open' AND i.due_date IS NOT"
                " NULL AND i.due_date >= ? AND i.due_date <= ?",
                (*params, today, horizon))]
    rows += [[r["close_date"], "Deadline", r["client_code"],
              "Application deadline", r["opp_title"]]
             for r in database.query(
                 "SELECT o.close_date, o.title opp_title, c.client_code"
                 " FROM applications a JOIN opportunities o ON"
                 " o.id=a.opportunity_id JOIN clients c ON c.id=a.client_id"
                 f" WHERE {where} AND a.stage IN ('shortlisted', 'preparing')"
                 " AND o.close_date >= ? AND o.close_date <= ?",
                 (*params, today, horizon))]
    return sorted(rows, key=lambda r: (r[0] or "", r[2]))


def rows_r3():
    where, params = scope.visible_clients_clause()
    return [[r["client_code"], r["opp_title"], r["funder_name"],
             r["award_amount"], r["award_date"], r["submit_date"]]
            for r in database.query(
                "SELECT a.*, o.title opp_title, o.funder_name, c.client_code"
                " FROM applications a JOIN opportunities o ON"
                " o.id=a.opportunity_id JOIN clients c ON c.id=a.client_id"
                f" WHERE {where} AND a.award_date IS NOT NULL"
                " ORDER BY a.award_date DESC", params)]


def rows_r4():
    """One aggregate pass: LEFT JOIN keeps clients with no applications, the
    conditional SUMs give 0 (never NULL) when none matched, and the YTD
    COALESCE keeps the 0-for-no-awards the per-client query returned."""
    where, params = scope.visible_clients_clause()
    year_start = database.today()[:4] + "-01-01"
    return [[r["client_code"], r["total"], r["shortlisted"], r["preparing"],
             r["submitted"], r["awarded"], r["ytd"], r["last_activity"]]
            for r in database.query(
                "SELECT c.client_code, COUNT(a.id) total,"
                " SUM(CASE WHEN a.stage='shortlisted' THEN 1 ELSE 0 END)"
                " shortlisted,"
                " SUM(CASE WHEN a.stage='preparing' THEN 1 ELSE 0 END)"
                " preparing,"
                " SUM(CASE WHEN a.stage='submitted' THEN 1 ELSE 0 END)"
                " submitted,"
                " SUM(CASE WHEN a.stage IN ('awarded', 'closed') THEN 1 ELSE 0"
                " END) awarded,"
                " COALESCE(SUM(CASE WHEN a.award_date >= ? THEN a.award_amount"
                " END), 0) ytd, MAX(a.updated_at) last_activity"
                " FROM clients c LEFT JOIN applications a ON a.client_id=c.id"
                f" WHERE {where} GROUP BY c.id ORDER BY c.client_code",
                (year_start, *params))]


def rows_r5():
    """Two queries whatever the source count: one grouped opportunity count
    (LEFT JOIN, so a source with none still lists at 0) and one pass over the
    latest sync run per source (absent -> the same all-None tail as before)."""
    latest = {r["source_id"]: r for r in database.query(
        "SELECT * FROM sync_runs WHERE id IN (SELECT MAX(id) FROM sync_runs"
        " GROUP BY source_id)")}
    out = []
    for s in database.query(
            "SELECT s.*, COUNT(o.id) n FROM sources s LEFT JOIN opportunities"
            " o ON o.source_id=s.id GROUP BY s.id ORDER BY s.source_name"):
        run = latest.get(s["id"])
        out.append([s["source_name"], s["kind"], s["n"], s["last_sync_at"],
                    run["status"] if run else None,
                    run["added"] if run else None,
                    run["updated"] if run else None,
                    run["closed"] if run else None,
                    run["quarantined"] if run else None,
                    run["message"] if run else None])
    return out


ROW_BUILDERS = {"R1": rows_r1, "R2": rows_r2, "R3": rows_r3, "R4": rows_r4,
                "R5": rows_r5}


def csv_text(report_id, rows):
    """The exact CSV body of an export — header, then formula-safe cells."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(spec.REPORTS[report_id]["columns"])
    writer.writerows(csvout.csv_safe(row) for row in rows)
    return buf.getvalue()


def md_text(report_id, rows):
    """The exact Markdown body of an export — title, then one table."""
    report = spec.REPORTS[report_id]
    lines = [f"# {report['name']}", "",
             "| " + " | ".join(report["columns"]) + " |",
             "|" + "---|" * len(report["columns"])]
    lines += ["| " + " | ".join("" if v is None else str(v) for v in row)
              + " |" for row in rows]
    return "\n".join(lines) + "\n"


@bp.route("/reports")
def index():
    visible = {rid: r for rid, r in spec.REPORTS.items()
               if not (r.get("internal_only") and scope.is_client_user())}
    return render_template("reports.html", reports=visible)


@bp.route("/reports/<report_id>")
def view(report_id):
    report = spec.REPORTS.get(report_id)
    if report is None or (report.get("internal_only")
                          and scope.is_client_user()):
        abort(404)
    rows = ROW_BUILDERS[report_id]()
    fmt = request.args.get("format")
    if fmt in ("csv", "md"):
        database.audit("export", "reports", None,
                       summary=f"{report_id} exported as {fmt}")
    if fmt == "csv":
        return csvout.download(csv_text(report_id, rows), report_id.lower())
    if fmt == "md":
        return Response(md_text(report_id, rows), mimetype="text/markdown",
                        headers={"Content-Disposition": "attachment;"
                                 f" filename={report_id.lower()}.md"})
    return render_template("report_view.html", report_id=report_id,
                           report=report, rows=rows)


# --- CLI --------------------------------------------------------------------
# There is no logged-in user outside a request, so visible_clients_clause()
# falls to the whole portfolio and a bare CLI export is the operator view:
# every client's data. That is deliberate — it is what "your data is a file on
# this laptop" promises. It is also a liability, so the command says what it is
# in its help, on stdout, and in the manifest it writes.
#   --client-code CODE narrows it to one client's extract — the file you hand a
# single grantee. It scopes exactly the way that grantee's own login would: by
# setting g.user, so the row builders reuse their one copy of the report SQL
# (no scoped duplicate), R5 (internal source health) drops out as it does for a
# client user on the web, and the documents query joins through to that client.

def _write(path, text):
    """newline='' so the csv module's \\r\\n reaches the file untranslated: the
    CSV on disk is byte-for-byte the browser download."""
    path.write_text(text, encoding="utf-8", newline="")


@bp.cli.command("export-all")
@click.argument("directory", type=click.Path(file_okay=False, path_type=Path))
@click.option("--client-code", "client_code", metavar="CODE",
              help="Scope to ONE client's extract (its R1-R4 and documents)"
                   " instead of the full every-client dump.")
@click.option("--force", is_flag=True,
              help="Overwrite an export already sitting in DIRECTORY.")
def export_all_command(directory, client_code, force):
    """Write every report (CSV and Markdown) plus every generated document.

    WARNING: with no --client-code this is a FULL DATA DUMP of EVERY client —
    all pipelines, award histories and documents, in plain files anyone who can
    read the directory can read. Guard the output like the database itself.

    --client-code CODE narrows it to that one client's extract (R1-R4 scoped to
    them and only their documents; R5 source health is dropped), the file you
    hand a single grantee.

    DIRECTORY is created if missing; a non-empty one is refused unless --force,
    so a previous export is never silently overwritten. The export drops its
    own .gitignore, so it cannot be committed by accident.
    """
    client = None
    if client_code is not None:
        client = database.one("SELECT * FROM clients WHERE client_code=?",
                              (client_code,))
        if client is None:
            raise click.ClickException(
                f"No client with code {client_code!r}. Drop --client-code for"
                " the full export, or name a client that exists.")
        # Scope every report the way this client's own login does: the row
        # builders read g.user, so the extract reuses their one copy of the
        # report SQL rather than growing a scoped duplicate.
        g.user = {"id": None, "role": spec.CLIENT_ROLES[0],
                  "client_id": client["id"]}
    directory.mkdir(parents=True, exist_ok=True)
    existing = list(directory.iterdir())
    if existing and not force:
        raise click.ClickException(
            f"{directory} already holds {len(existing)} entry/entries. Re-run"
            " with --force to overwrite that export, or name an empty one.")
    if existing:
        click.echo(f"Overwriting the previous export in {directory}.")
    if client is not None:
        scope_line = (f"ONE client — {client['client_code']}"
                      f" ({client['client_name']})")
        click.echo(f"CLIENT EXPORT: {scope_line}. Hand it to that grantee"
                   " only.")
    else:
        total = database.one("SELECT COUNT(*) n FROM clients")["n"]
        scope_line = f"EVERY client — full data dump ({total} clients)"
        click.echo(f"FULL EXPORT: {scope_line}. Anyone who can read"
                   f" {directory} can read all of it.")
    manifest = []
    for report_id, report in spec.REPORTS.items():
        if client is not None and report.get("internal_only"):
            continue  # R5 is internal source health, not one client's data
        rows = ROW_BUILDERS[report_id]()
        stem = report_id.lower()
        _write(directory / f"{stem}.csv", csv_text(report_id, rows))
        _write(directory / f"{stem}.md", md_text(report_id, rows))
        manifest.append(f"{stem}.csv, {stem}.md  —  {len(rows)} row(s)"
                        f"  —  {report['name']}")
    if client is not None:
        docs = database.query(
            "SELECT d.* FROM generated_documents d JOIN applications a"
            " ON a.id=d.application_id WHERE a.client_id=? ORDER BY d.id",
            (client["id"],))
    else:
        docs = database.query("SELECT * FROM generated_documents ORDER BY id")
    docs_dir = directory / "documents"
    docs_dir.mkdir(exist_ok=True)
    for doc in docs:
        # The web download's own naming. d.id is the primary key, so two
        # documents of one type on one application cannot collide.
        _write(docs_dir / f"{doc['doc_type']}-{doc['application_id']}"
                          f"-{doc['id']}.md", doc["body_md"])
    _write(directory / "MANIFEST.txt",
           "GrantPath export\n"
           f"Written: {database.now()}\n"
           f"Scope:   {scope_line}\n\n" + "\n".join(manifest)
           + f"\ndocuments/  —  {len(docs)} generated document(s)\n")
    _write(directory / ".gitignore", "*\n")
    database.audit("export", "reports", None,
                   summary=f"export-all via CLI: {len(manifest)} report(s),"
                           f" {len(docs)} document(s); scope: {scope_line}")
    click.echo(f"Wrote {len(manifest) * 2} report file(s) and {len(docs)}"
               f" document(s) to {directory}.")


def rows_fresh(days):
    """Fresh matches per client: (code, shown_rows, extra_count, total).

    A fresh match is an open opportunity scoring at least the dashboard
    highlight, first seen in the last `days` days, and not yet shortlisted —
    the same set the dashboard's fresh column counts (via
    `matching.matches_for_clients`), narrowed to recently-seen rows so a nightly
    run stays quiet unless something genuinely arrived. `first_seen` is an ISO
    stamp that sorts lexically, so the string compare is a date compare. Rows
    are capped per client (matches arrive score-sorted) to keep the email
    scannable; `extra_count` carries the overflow and `total` the true count.
    """
    where, params = scope.visible_clients_clause()
    clients = database.query(
        f"SELECT c.id, c.client_code FROM clients c WHERE {where}"
        " ORDER BY c.client_code", params)
    if not clients:
        return []
    ids = [c["id"] for c in clients]
    cutoff = database.now(offset_seconds=-days * 86400)
    ranked = matching.matches_for_clients(
        ids, min_score=spec.MATCH_HIGHLIGHT_SCORE)
    marks = ",".join("?" * len(ids))
    shortlisted = {}
    for r in database.query(
            "SELECT client_id, opportunity_id FROM applications"
            f" WHERE client_id IN ({marks})", ids):
        shortlisted.setdefault(r["client_id"], set()).add(r["opportunity_id"])
    out = []
    for c in clients:
        taken = shortlisted.get(c["id"], set())
        fresh = [m for m in ranked.get(c["id"], [])
                 if m["opp"]["id"] not in taken
                 and m["opp"]["first_seen"] >= cutoff]
        if not fresh:
            continue
        shown = fresh[:spec.DIGEST_FRESH_PER_CLIENT]
        rows = [[c["client_code"], m["score"], m["opp"]["title"],
                 m["opp"]["close_date"]] for m in shown]
        out.append((c["client_code"], rows, len(fresh) - len(shown),
                    len(fresh)))
    return out


@bp.cli.command("digest")
@click.option("--days", default=14, show_default=True, type=click.IntRange(1),
              help="How far ahead to look.")
def digest_command(days):
    """What falls due and what is newly available in the next/last DAYS days.

    Two sections, for cron: deadlines (R2, narrowed) and fresh matches — open
    opportunities scoring at least the dashboard highlight, first seen in the
    window and not yet shortlisted. Silent when both are empty, so a nightly
    job mails nothing on a quiet night and the mail that does arrive means
    something. Exit code is 0 either way — "nothing to report" is normal
    operation and must never page anyone; only a real failure (unreadable
    database) exits non-zero. Covers every client: send it to an operator,
    not to a grantee.
    """
    due = rows_r2(days)
    fresh = rows_fresh(days)
    if not due and not fresh:
        return
    if due:
        click.echo(f"GrantPath: {len(due)} item(s) due in the next {days} days"
                   " (all clients)")
        for date_, kind, code, item, application in due:
            click.echo(f"  {date_ or '(no date)'}  {code:<8}  {kind:<9}  {item}"
                       f"  —  {application}")
    if fresh:
        if due:
            click.echo("")
        total = sum(client_total for _, _, _, client_total in fresh)
        click.echo(f"GrantPath: {total} new match(es) in the last {days}"
                   " days (all clients)")
        for code, rows, extra, _ in fresh:
            for _, score, title, close in rows:
                click.echo(f"  {code:<8}  score {score:<3}  {title}"
                           f"  —  closes {close or '(no deadline)'}")
            if extra:
                click.echo(f"  {code:<8}  … and {extra} more")
