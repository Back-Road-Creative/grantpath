"""Sources & Sync screen: the app's explicit online step.

The catalog is offline between syncs; a consultant presses the button (or
runs the CLI) to refresh it. Client users never see this screen.
"""

import click
from flask import Blueprint, current_app, flash, redirect, render_template, \
    url_for

from .. import catalog, db as database, grants_gov, spec
from ..auth import internal_roles

bp = Blueprint("sync", __name__)


@bp.route("/sources")
@internal_roles
def sources():
    # Where a stranded run is visible is where it gets cleaned up: a run whose
    # process died says 'running' forever and blocks every later sync.
    catalog.reap_stale_runs()
    rows = database.query("SELECT * FROM sources ORDER BY source_name")
    runs = database.query(
        "SELECT r.*, s.source_name FROM sync_runs r JOIN sources s ON"
        " s.id=r.source_id ORDER BY r.id DESC LIMIT 20")
    counts = {r["source_id"]: r["n"] for r in database.query(
        "SELECT source_id, COUNT(*) n FROM opportunities GROUP BY source_id")}
    return render_template("sources.html", sources=rows, runs=runs,
                           counts=counts,
                           attribution=spec.GRANTS_GOV_ATTRIBUTION)


@bp.route("/sources/<int:source_id>/sync", methods=("POST",))
@internal_roles
def run_sync(source_id):
    source = database.one("SELECT * FROM sources WHERE id=?", (source_id,))
    if source is None or source["kind"] != "api":
        flash("Only API sources can be synced; CSV sources are imported.",
              "error")
        return redirect(url_for("sync.sources"))
    # A sweep is minutes of paced HTTP: the request claims the run and returns,
    # a worker sweeps, and this page polls sync_runs for the outcome.
    run_id, live = catalog.start_sync(current_app._get_current_object(),
                                      source["source_key"])
    if run_id is None:
        flash(f"A sync of {source['source_name']} is already running (started"
              f" {live['started_at']}). Its result appears under Recent runs.",
              "error")
    else:
        flash("Sync started in the background. This page refreshes while it"
              " runs; the result lands under Recent runs.", "ok")
    return redirect(url_for("sync.sources"))


@bp.route("/sources/quick-sync", methods=("POST",))
@internal_roles
def quick_sync():
    # Quick sync narrows the sweep to what was posted since the last successful
    # sync; when no bucket covers the gap, quick_sync_kwargs returns None and we
    # forward nothing, so start_sync falls back to a full sweep (as the CLI does).
    kwargs = quick_sync_kwargs()
    run_id, live = catalog.start_sync(current_app._get_current_object(),
                                      **(kwargs or {}))
    if run_id is None:
        flash("A sync is already running (started"
              f" {live['started_at']}). Its result appears under Recent runs.",
              "error")
    else:
        flash("Quick sync started in the background. This page refreshes while"
              " it runs; the result lands under Recent runs.", "ok")
    return redirect(url_for("sync.sources"))


def quick_sync_kwargs(source_key=grants_gov.SOURCE_KEY, fetcher=None):
    """run_sync kwargs narrowing the sweep to what was posted since the last
    *successful* sync — or None when no bucket covers the gap and the caller
    owes a full sweep instead.

    Keying off `sources.last_sync_at` is safe precisely because run_sync writes
    it only on an 'ok' run: a failed or abandoned run leaves it where it was,
    so the next quick sync re-covers the window that failure missed instead of
    stepping over it. A capped detail batch is safe too — its remainder is
    found by `detail_synced_at IS NULL`, not by date.

    `full_sweep=False` rides along as a safety interlock, not as scope: it is
    what stops a filtered result set being read as evidence that what is
    absent from it has closed."""
    source = catalog.source_by_key(source_key)
    date_range = grants_gov.date_range_since(source["last_sync_at"])
    if date_range is None:
        return None
    return {"full_sweep": False,
            "fetcher": grants_gov.since_fetcher(
                fetcher or grants_gov.http_fetch, date_range)}


def register_cli(app):
    @app.cli.command("sync")
    @click.option("--quick", is_flag=True, help="Sweep only what was posted"
                  " since the last successful sync. Never closes anything;"
                  " sweeps fully if the gap is too wide to cover.")
    def sync_command(quick):
        """Run the Grants.gov sync from the terminal (same engine as the UI).

        Foreground — cron wants the result, not a handle — and exits non-zero
        on anything but an 'ok' run, so failure is detectable without parsing.
        """
        kwargs = quick_sync_kwargs() if quick else None
        if quick and kwargs is None:
            print("quick sync cannot cover the gap since the last successful"
                  " sync — sweeping fully instead")
        run = catalog.run_sync(grants_gov.SOURCE_KEY, **(kwargs or {}))
        if run["status"] == "running":  # refused: another run holds the slot
            print(f"refused: a sync started {run['started_at']} is already"
                  " running")
            raise SystemExit(1)
        print(f"{run['status']}: +{run['added']} ~{run['updated']}"
              f" closed {run['closed']} quarantined {run['quarantined']}"
              + (f" — {run['message']}" if run["message"] else ""))
        if run["status"] != "ok":
            raise SystemExit(1)
