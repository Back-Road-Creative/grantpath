"""Opportunity catalog UI: faceted FTS search + detail, and the CSV connector.

Search needs no free text to be useful: click-facets (category, eligible org
type, geography, deadline window, amount band, source, status) over the
synced catalog, default-sorted deadline-soonest. The CSV import is the v1
answer for state portals and foundation lists: per-row spec-driven
validation, dry-run report by default, atomic whole-file commit, and
(source, record) upsert so re-imported packs update in place.

A dry run writes nothing at all — not even the CSV source row it names; the
validated rows are stashed server-side so one click commits them.
"""

import csv
import io
import json
import secrets
import time
from pathlib import Path

import click
from flask import Blueprint, abort, current_app, flash, g, redirect, \
    render_template, request, session, url_for

from .. import catalog, db as database, pipeline, spec, validation
from ..auth import internal_roles

# How long a clean dry run stays committable before the sweep reclaims it.
IMPORT_STASH_TTL = 3600  # seconds

bp = Blueprint("opportunities", __name__)


def _fts_query(raw):
    """User text -> safe FTS5 MATCH string: each token quoted (implicit AND)."""
    tokens = [t.replace('"', "") for t in (raw or "").split()]
    return " ".join(f'"{t}"' for t in tokens if t)


def search_opportunities(args):
    """(rows, total, filters) for the catalog search screen."""
    filters = {key: (args.get(key) or "").strip() for key in
               ("q", "category", "org_type", "geography", "window", "band",
                "source_id", "status")}
    where, params = [], []
    match = _fts_query(filters["q"])
    if match:
        where.append("o.id IN (SELECT rowid FROM opportunities_fts"
                     " WHERE opportunities_fts MATCH ?)")
        params.append(match)
    if filters["category"] in spec.FOCUS_AREA_KEYS:
        where.append("o.category=?")
        params.append(filters["category"])
    if filters["org_type"] in spec.ORG_TYPE_KEYS:
        where.append("EXISTS (SELECT 1 FROM opportunity_org_types t WHERE"
                     " t.opportunity_id=o.id AND t.org_type=?)")
        params.append(filters["org_type"])
    if filters["geography"] in spec.GEOGRAPHIES:
        if filters["geography"] == "US":
            where.append("o.geography='US'")
        else:  # a state filter also matches national (US) opportunities
            where.append("o.geography IN (?, 'US')")
            params.append(filters["geography"])
    if filters["window"] in [str(w) for w in spec.DEADLINE_WINDOWS]:
        where.append("o.close_date IS NOT NULL AND o.close_date >= ? AND"
                     " o.close_date <= date(?, ?)")
        today = database.today()
        params += [today, today, f"+{filters['window']} days"]
    if filters["band"] in spec.AMOUNT_BAND_KEYS:
        lo, hi = spec.AMOUNT_BAND_RANGE[filters["band"]]
        where.append("(o.amount_floor IS NOT NULL OR o.amount_ceiling IS NOT"
                     " NULL) AND (o.amount_ceiling IS NULL OR"
                     " o.amount_ceiling >= ?)")
        params.append(lo)
        if hi is not None:
            where.append("(o.amount_floor IS NULL OR o.amount_floor <= ?)")
            params.append(hi)
    if filters["source_id"].isdigit():
        where.append("o.source_id=?")
        params.append(int(filters["source_id"]))
    if filters["status"] in spec.OPP_STATUSES:
        where.append("o.status=?")
        params.append(filters["status"])
    elif filters["status"] != "all":  # default: open statuses only
        where.append(f"o.status IN ({','.join('?' * len(spec.OPP_OPEN_STATUSES))})")
        params += spec.OPP_OPEN_STATUSES
        # Mirror the matches list (matching._OPEN_WHERE): the default open view
        # also drops opportunities whose deadline has passed. A NULL close_date
        # is "no deadline posted", not expired, so it stays. This rides the
        # default branch on purpose — an explicit status pick or "all" is a
        # deliberate ask to see everything, so those views still show expired
        # rows rather than silently hiding what the operator asked for.
        where.append("(o.close_date IS NULL OR o.close_date >= ?)")
        params.append(database.today())
    clause = " AND ".join(where) or "1=1"
    # Fetch one row past the cap. A short read means the rows in hand *are*
    # the whole result, so the COUNT is pure waste; only an over-full read
    # (the "Showing N of M" case) has to pay for it.
    rows = database.query(
        "SELECT o.*, s.source_name FROM opportunities o JOIN sources s ON"
        f" s.id=o.source_id WHERE {clause} ORDER BY o.close_date IS NULL,"
        " o.close_date, o.id LIMIT ?", (*params, spec.LIST_MAX_ROWS + 1))
    if len(rows) <= spec.LIST_MAX_ROWS:
        return rows, len(rows), filters
    total = database.one(
        f"SELECT COUNT(*) n FROM opportunities o WHERE {clause}", params)["n"]
    return rows[:spec.LIST_MAX_ROWS], total, filters


@bp.route("/opportunities")
def list_opportunities():
    rows, total, filters = search_opportunities(request.args)
    sources = database.query("SELECT id, source_name FROM sources"
                             " ORDER BY source_name")
    return render_template("opportunities.html", opportunities=rows,
                           total=total, filters=filters, sources=sources)


@bp.route("/opportunities/<int:opp_id>")
def opportunity_detail(opp_id):
    row = database.one(
        "SELECT o.*, s.source_name, s.source_key FROM opportunities o JOIN"
        " sources s ON s.id=o.source_id WHERE o.id=?", (opp_id,))
    if row is None:
        abort(404)
    org_types = [r["org_type"] for r in database.query(
        "SELECT org_type FROM opportunity_org_types WHERE opportunity_id=?"
        " ORDER BY org_type", (opp_id,))]
    return render_template("opportunity_detail.html", opp=row,
                           org_types=org_types,
                           attribution=spec.GRANTS_GOV_ATTRIBUTION
                           if row["source_key"] == "grants_gov" else None)


def _validate_row(raw, seen):
    """(fields, org_types, errors, key) for one CSV row."""
    if None in raw:  # DictReader parks extra cells beyond the header under None
        return {}, None, {"row": "More cells than the header row."}, ""
    errors = {}
    for col, cell in raw.items():
        if isinstance(cell, str) and cell.strip().startswith(("=", "+", "-", "@")):
            errors[col] = "Cell starts with a formula character (=, +, -, @)."
    values, errs = validation.validate_fields(spec.OPP_IMPORT_FIELDS, raw)
    errors.update(errs)
    key = values.get("source_record_id") or ""
    if key and "source_record_id" not in errors and key in seen:
        errors["source_record_id"] = "Duplicate Record ID within the file."
    seen.add(key)
    org_types = None
    raw_types = values.pop("org_types", None)
    if raw_types:
        org_types = [t.strip() for t in raw_types.split(";") if t.strip()]
        bad = [t for t in org_types if t not in spec.ORG_TYPE_KEYS]
        if bad:
            errors["org_types"] = f"Unknown org type(s): {', '.join(bad)}."
    floor, ceiling = values.get("amount_floor"), values.get("amount_ceiling")
    if floor is not None and ceiling is not None and ceiling < floor:
        errors["amount_ceiling"] = "Amount Ceiling is below Amount Floor."
    return values, org_types, errors, key


def _build_report(rows):
    """Validate every parsed row. Returns (report, error count)."""
    report, seen = [], set()
    for line, raw in enumerate(rows, 2):  # line 1 is the header
        values, org_types, errors, key = _validate_row(raw, seen)
        report.append({"line": line, "key": key, "errors": errors,
                       "values": values, "org_types": org_types})
    return report, sum(1 for r in report if r["errors"])


def _commit_report(report, source, pending):
    """Land a valid report. A newly named source is inserted *inside* this
    transaction, so the whole import — source row included — lands or none.

    A re-import that moves a close_date is reconciled exactly as the sync path
    reconciles a moved deadline: `shifts` collects each changed close_date
    during the write and, once it has committed, is handed to
    pipeline.reconcile_due_dates() so the checklist due dates hanging off that
    deadline are re-derived (mirrors catalog._run_grants_gov)."""
    outcomes = {"added": 0, "updated": 0, "unchanged": 0}
    shifts = []
    with database.transaction():  # the whole file lands, or none of it
        if source is None:
            sid = database.insert(
                "sources", pending,
                summary=f"CSV source '{pending['source_name']}' registered")
            source = database.one("SELECT * FROM sources WHERE id=?", (sid,))
        for row in report:
            outcome = catalog.upsert_opportunity(
                source["id"], row["values"], org_types=row["org_types"],
                shifts=shifts)
            outcomes[outcome] += 1
            row["outcome"] = outcome
        database.audit("sync", "sources", source["id"],
                       summary=f"CSV import into {source['source_key']}:"
                               f" +{outcomes['added']} ~{outcomes['updated']}"
                               f" ={outcomes['unchanged']}")
    if shifts:  # on committed data, no lock held — as the sync path does
        pipeline.reconcile_due_dates(shifts)
    return outcomes, source


def _stash_path(token):
    """A stash file path, or None. Every touch sweeps the directory of anything
    past its TTL, so an abandoned dry run reclaims itself: no cron, no orphans."""
    directory = Path(current_app.instance_path) / "import_stash"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    cutoff = time.time() - IMPORT_STASH_TTL
    for stale in directory.glob("*.json"):
        if stale.stat().st_mtime < cutoff:
            stale.unlink(missing_ok=True)
    return directory / f"{token}.json" if token and token.isalnum() else None


def _stash_take():
    """Pop this session's stash. Single use — token and file both go before a
    byte is written, so a double submit cannot import twice."""
    path = _stash_path(session.pop("import_stash", None))
    if path is None:
        return None
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    finally:
        path.unlink(missing_ok=True)
    return payload if payload.get("user_id") == g.user["id"] else None


def _stash_write(rows, form):
    """Hold a clean dry run's raw rows under a random token: 0600 inside the
    0700 instance directory, the token only ever in the signed session cookie
    — never in a URL, a form field or the page — so no other session can name
    it."""
    token = secrets.token_hex(32)
    path = _stash_path(token)
    path.touch(mode=0o600)
    path.write_text(json.dumps(
        {"user_id": g.user["id"], "rows": rows,
         "form": {"source_id": form.get("source_id", ""),
                  "new_source_name": form.get("new_source_name", "")}}))
    session["import_stash"] = token


def _land(rows, source, pending):
    """Re-validate and, if every row still passes, land the file."""
    report, bad = _build_report(rows)
    if bad:
        flash(f"Nothing imported: {bad} row(s) failed validation.", "error")
        return report
    outcomes, _ = _commit_report(report, source, pending)
    flash(f"Imported: {outcomes['added']} added, {outcomes['updated']}"
          f" updated, {outcomes['unchanged']} unchanged.", "ok")
    return report


def _parse_csv(data):
    """(rows, error) for raw CSV bytes — one reader for the upload and the CLI."""
    try:
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    except UnicodeDecodeError:
        rows = None
    if not rows:
        return None, "Choose a UTF-8 CSV file with a header row plus data rows."
    if len(rows) > spec.IMPORT_MAX_ROWS:
        return None, f"A file may hold at most {spec.IMPORT_MAX_ROWS} data rows."
    return rows, None


def _run_upload(form, upload):
    """Handle an uploaded file. None = rejected outright; the caller redirects."""
    source, pending, error = _resolve_source(form)
    rows = None
    if not error:
        rows, error = _parse_csv(
            upload.read() if upload and upload.filename else b"")
    if error:
        flash(error, "error")
        return None
    _stash_take()  # whatever was stashed before, this run supersedes it
    if form.get("commit") == "on":
        return _land(rows, source, pending)
    report, bad = _build_report(rows)
    if bad:
        flash(f"Dry run: {len(report) - bad} row(s) valid, {bad} error(s);"
              " nothing imported.", "error")
    else:
        _stash_write(rows, form)
        flash(f"Dry run: {len(report)} row(s) valid, 0 error(s); nothing"
              " imported — use the Commit this dry run button.", "ok")
    return report


def _commit_stashed():
    """Land the dry run this session just validated. Source and rows both go
    back through the request path's checks: the stash is input, never trust."""
    payload = _stash_take()
    if payload is None:
        flash("That dry run is no longer available — upload the file again.",
              "error")
        return None
    source, pending, error = _resolve_source(payload["form"])
    if error:
        flash(error, "error")
        return None
    return _land(payload["rows"], source, pending)


@bp.route("/opportunities/import", methods=("GET", "POST"))
@internal_roles
def bulk_import():
    """Dry-run by default; commit lands the whole file in one transaction."""
    report = None
    if request.method == "POST":
        report = (_commit_stashed() if request.form.get("commit_stash")
                  else _run_upload(request.form, request.files.get("csv_file")))
        if report is None:
            return redirect(url_for("opportunities.bulk_import"))
    return render_template(
        "opp_import.html", report=report, columns=spec.OPP_IMPORT_COLUMNS,
        stashed=bool(session.get("import_stash")),
        sources=database.query("SELECT * FROM sources WHERE kind='csv'"
                               " ORDER BY source_name"))


def _resolve_source(form):
    """(existing source row, pending new-source fields, error) — exactly one
    of the first two is set. Resolving never writes: a dry run must leave the
    database untouched, so a newly named source is only created at commit."""
    new_name = (form.get("new_source_name") or "").strip()
    if new_name:
        key = "csv_" + "".join(c if c.isalnum() else "_"
                               for c in new_name.lower())[:40].strip("_")
        if database.one("SELECT 1 FROM sources WHERE source_key=?", (key,)):
            return None, None, f"A source named like '{new_name}' already exists."
        return None, {"source_key": key, "source_name": new_name,
                      "kind": "csv"}, None
    try:
        source_id = int(form.get("source_id") or "")
    except ValueError:
        return None, None, "Choose a CSV source or name a new one."
    row = database.one("SELECT * FROM sources WHERE id=? AND kind='csv'",
                       (source_id,))
    if row is None:
        return None, None, "Choose a CSV source or name a new one."
    return row, None, None


@bp.cli.command("import-csv")
@click.argument("source_key")
@click.argument("csv_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--commit", is_flag=True,
              help="Land the file. Without it the run is a dry run.")
def import_csv_command(source_key, csv_path, commit):
    """Import a CSV pack into an existing CSV source: same validation, upsert
    and all-or-nothing transaction as the web import, dry run by default."""
    source = database.one("SELECT * FROM sources WHERE source_key=? AND"
                          " kind='csv'", (source_key,))
    if source is None:
        raise click.ClickException(f"No CSV source with key '{source_key}'.")
    rows, error = _parse_csv(Path(csv_path).read_bytes())
    if error:
        raise click.ClickException(error)
    report, bad = _build_report(rows)
    for row in report:
        for field, message in row["errors"].items():
            click.echo(f"line {row['line']}: {field}: {message}")
    if bad:
        raise click.ClickException(
            f"Nothing imported: {bad} row(s) failed validation.")
    if not commit:
        click.echo(f"Dry run: {len(report)} row(s) valid, 0 error(s); nothing"
                   " imported. Re-run with --commit to land them.")
        return
    outcomes, _ = _commit_report(report, source, None)
    click.echo(f"Imported: {outcomes['added']} added,"
               f" {outcomes['updated']} updated,"
               f" {outcomes['unchanged']} unchanged.")
