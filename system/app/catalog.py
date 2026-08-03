"""Catalog sync engine: upsert, closing rules, run bookkeeping.

A sync run is atomic over the catalog: every insert/update/close lands inside
one transaction, or none of it does (a malformed upstream record is
quarantined — counted and skipped — but an upstream failure rolls the whole
run back). The sync_runs row itself is written outside the transaction so a
failed run stays visible with its error message. The atomic unit is the
sweep: the detail-backlog batches that follow it are independent transactions
and every detail write is idempotent, so a batch lost to an upstream failure
costs the run enrichment, never catalog changes.

*No network work happens inside that transaction.* The page sweep and the
per-id detail fetches — each paced by a ~1.1s politeness pause — run first and
are buffered in memory; the write transaction opens only once every byte is in
hand. transaction() takes SQLite's exclusive write lock via BEGIN IMMEDIATE, so
holding it across a sync's worth of HTTP would block every other writer in the
app past its 5s busy_timeout.

Only a *full sweep* (unfiltered, fully paged) may mark vanished items closed:
an item missing from a filtered or partial result set is not evidence it
closed.

A run row is also the lock that keeps two sweeps from overlapping — see
claim_run(), which is what lets start_sync() hand the sweep to a worker.
"""

import os
import socket
import threading
import time

from . import db as database
from . import grants_gov, pipeline, spec

# Run ids owned by a worker alive in *this* process; the reaper skips them, so
# a live run cannot be failed out from under itself. Empty after a restart —
# exactly when the time cutoff has to do the work instead.
_live_runs = set()

# Catalog columns a connector may supply. Everything else is engine-owned.
_UPSERT_FIELDS = ["opp_number", "title", "funder_name", "synopsis", "category",
                  "geography", "amount_floor", "amount_ceiling", "open_date",
                  "close_date", "status", "raw_url"]


# Fields the per-id detail fetch owns once it has run: a later shallow sweep
# must not churn them back to the coarser search-hit values.
_DETAIL_OWNED = ("close_date",)


def _diff(row, fields, shallow=False):
    """Compare one normalized record against its catalog row (None if new).

    Returns (values_to_write, 'added' | 'updated' | 'unchanged'). Pure read —
    the sync engine reuses it to plan a run before it opens a write
    transaction, so the plan costs no lock time.
    """
    values = {k: fields[k] for k in _UPSERT_FIELDS if k in fields}
    if shallow and row is not None and row["detail_synced_at"] is not None:
        for key in _DETAIL_OWNED:
            values.pop(key, None)
    if row is None:
        return values, "added"
    changed = {k: v for k, v in values.items() if row[k] != v}
    return changed, ("updated" if changed else "unchanged")


def upsert_opportunity(source_id, fields, org_types=None, stamp=None,
                       shallow=False, shifts=None):
    """Insert or update one normalized record. Returns 'added' | 'updated'
    | 'unchanged'. Upsert key: (source_id, source_record_id). `shallow=True`
    marks a search-sweep upsert, which defers to detail-owned fields on rows
    whose detail has already been fetched.

    `shifts`, when given, collects (opportunity_id, old_close, new_close) for every row whose
    close_date this write actually *changes* — not merely touches, since a run re-stamps last_seen
    across the whole catalog. Checklist due dates hang off close_date, so a moved deadline is the
    one catalog change that invalidates work already on the consultant's list; the list goes to
    pipeline.reconcile_due_dates() once the writes have committed.

    A row with nothing to change and its last_seen already at `stamp` is left
    alone entirely — every UPDATE on opportunities re-tokenizes the row
    through the opportunities_fts_au trigger, so a no-op write is not free.
    """
    stamp = stamp or database.now()
    record_id = fields["source_record_id"]
    row = database.one(
        "SELECT * FROM opportunities WHERE source_id=? AND source_record_id=?",
        (source_id, record_id))
    values, outcome = _diff(row, fields, shallow)
    if row is None:
        opp_id = database.insert(
            "opportunities",
            {"source_id": source_id, "source_record_id": record_id,
             "first_seen": stamp, "last_seen": stamp, **values},
            audit_action=None)
        _set_org_types(opp_id, org_types)
        return outcome
    if shifts is not None and "close_date" in values:
        shifts.append((row["id"], row["close_date"], values["close_date"]))
    if values or row["last_seen"] != stamp:
        database.update_row("opportunities", row["id"],
                            {"last_seen": stamp, **values}, audit_action=None)
    if org_types is not None:
        _set_org_types(row["id"], org_types)
    return outcome


def _set_org_types(opp_id, org_types):
    if org_types is None:
        return
    database.execute("DELETE FROM opportunity_org_types WHERE opportunity_id=?",
                     (opp_id,))
    for org_type in org_types:
        database.execute("INSERT INTO opportunity_org_types VALUES (?,?)",
                         (opp_id, org_type))


def mark_detail_synced(source_id, record_id, stamp=None):
    database.execute(
        "UPDATE opportunities SET detail_synced_at=? WHERE source_id=? AND"
        " source_record_id=?", (stamp or database.now(), source_id, record_id))


def _stage_seen(record_ids):
    """Stage this run's seen record ids in a TEMP table.

    A full sweep sees tens of thousands of records — far past SQLite's bound
    parameter ceiling — so the set-based bump and close below join against
    this table instead of an IN-list. TEMP lives on the connection, inside the
    caller's transaction, and dies with the app context.
    """
    db = database.get_db()
    db.execute("CREATE TEMP TABLE IF NOT EXISTS sync_seen"
               " (source_record_id TEXT PRIMARY KEY)")
    db.execute("DELETE FROM sync_seen")
    db.executemany("INSERT OR IGNORE INTO sync_seen VALUES (?)",
                   [(r,) for r in record_ids])


def _bump_last_seen(source_id, stamp):
    """One UPDATE for every staged record this run did not otherwise write.

    The `last_seen<>?` guard skips rows an insert/update already stamped, so
    no row is written — or re-tokenized by the FTS trigger — twice per run.
    """
    database.execute(
        "UPDATE opportunities SET last_seen=?, updated_at=? WHERE source_id=?"
        " AND last_seen<>? AND source_record_id IN (SELECT source_record_id"
        " FROM sync_seen)", (stamp, database.now(), source_id, stamp))


def close_vanished(source_id, seen_record_ids=None):
    """Full-sweep rule: open items of this source not seen this run closed.

    One set-based UPDATE, not a read-then-write loop. Pass the seen ids to
    stage them; pass None when the caller has already staged them.

    No audit rows are lost by going set-based: the per-row path called
    update_row with audit_action=None, so catalog writes have never been
    audited row by row. A sync's audit trail is the single run-level entry
    written by run_sync (which reports the closed count) plus the sync_runs
    row itself.

    closed_reason='vanished' marks these as closed by disappearing from the
    feed, not by the funder marking them closed. A funder-marked close arrives
    as an upsert of status='closed' and leaves closed_reason NULL (it is not an
    upsert field), so NULL-vs-'vanished' is exactly that distinction.
    """
    if seen_record_ids is not None:
        _stage_seen(seen_record_ids)
    marks = ",".join("?" * len(spec.OPP_OPEN_STATUSES))
    cursor = database.get_db().execute(
        "UPDATE opportunities SET status='closed', closed_reason='vanished',"
        f" updated_at=? WHERE source_id=? AND status IN ({marks}) AND"
        " source_record_id NOT IN (SELECT source_record_id FROM sync_seen)",
        (database.now(), source_id, *spec.OPP_OPEN_STATUSES))
    return cursor.rowcount


def source_by_key(source_key):
    row = database.one("SELECT * FROM sources WHERE source_key=?", (source_key,))
    if row is None:
        raise ValueError(f"unknown source '{source_key}'")
    return row


def _process_alive(pid):
    """Whether a process with this pid exists on this host. os.kill(pid, 0)
    delivers no signal but still validates the target: ProcessLookupError means
    it is gone, PermissionError means it lives under another user (alive)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reap_stale_runs(stale_after=spec.SYNC_STALE_AFTER):
    """Fail out sync_runs rows abandoned by a process that died mid-sweep.

    A kill -9 leaves a row claiming to be running forever, and since that row
    is also the lock, it blocks every later sync. _live_runs shields a run this
    process owns. For a run started on *this* host whose owner pid is recorded
    and gone, reaping is immediate — no wait for the clock. Every other case (a
    run from another host, a pid still alive, or a legacy row with no owner_pid)
    falls back to the age cutoff; db.now()'s format sorts lexically, so that is
    a plain string `<`. Reaped rows get status='abandoned', distinct from a run
    that ran to completion and 'failed'.

    PID-reuse caveat: an unrelated process on this host can inherit a dead run's
    pid and read as alive, so that run then waits out the cutoff instead of
    reaping at once — the safe direction, since a live run is never reaped."""
    cutoff = database.now(offset_seconds=-stale_after)
    host = socket.gethostname()
    reap = []
    for r in database.query(
            "SELECT id, started_at, owner_pid, owner_host FROM sync_runs"
            " WHERE status='running'"):
        if r["id"] in _live_runs:
            continue
        dead_here = (r["owner_host"] == host and r["owner_pid"] is not None
                     and not _process_alive(r["owner_pid"]))
        if dead_here or r["started_at"] < cutoff:
            reap.append(r["id"])
    for run_id in reap:
        database.update_row(
            "sync_runs", run_id, audit_action=None,
            fields={"status": "abandoned", "finished_at": database.now(),
                    "message": "abandoned — its process is gone. Sync again."})
    return len(reap)


def claim_run(source_key=grants_gov.SOURCE_KEY, full_sweep=True,
              stale_after=spec.SYNC_STALE_AFTER):
    """Reserve this source's one running slot: (run_id, None), or (None,
    live_row) when a sync for the source is already in flight. The reap, the
    check and the insert share one BEGIN IMMEDIATE, so racing claims serialize
    on SQLite's write lock and exactly one wins — across threads *and*
    processes (the UI and `flask sync` are different processes). owner_pid/host
    stamp who started the run so the reaper can prove a same-host run dead."""
    source = source_by_key(source_key)
    with database.transaction():
        reap_stale_runs(stale_after)
        live = database.one("SELECT * FROM sync_runs WHERE source_id=? AND"
                            " status='running' ORDER BY id DESC",
                            (source["id"],))
        if live is not None:
            return None, live
        return database.insert(
            "sync_runs", audit_action=None,
            fields={"source_id": source["id"], "started_at": database.now(),
                    "full_sweep": int(full_sweep), "owner_pid": os.getpid(),
                    "owner_host": socket.gethostname()}), None


def start_sync(app, source_key=grants_gov.SOURCE_KEY, **kwargs):
    """Claim the run, then hand the sweep to a background worker.

    A full sweep is minutes of paced HTTP; on the request thread it pins a
    worker and the operator's browser for all of it. The slot is claimed
    *here*, synchronously, so what the POST reports — started, or already
    running — is settled before the response and a double-click cannot start a
    second sweep. Returns (run_id, None) or (None, live_row)."""
    run_id, live = claim_run(source_key, kwargs.get("full_sweep", True))
    if run_id is None:
        return None, live

    def work():
        # A worker cannot borrow the request's app context or its connection:
        # get_db caches on `g`, teardown closes it, and sqlite3 connections are
        # single-thread. Its own context's teardown closes its own connection.
        # run_sync marks its own failures; anything that escapes it strands a
        # 'running' row, which is what reap_stale_runs is for.
        with app.app_context():
            run_sync(source_key, run_id=run_id, **kwargs)

    _dispatch(app, work)
    return run_id, None


def _dispatch(app, work):
    """Daemon thread on purpose: every sweep write is idempotent and the
    backlog resumable, so a worker lost at shutdown costs nothing a later run
    cannot redo, and the row it strands is reaped. Tests must install their own
    dispatcher — a real thread can outlive its test and reach the network."""
    spawn = app.config.get("SYNC_SPAWN")
    if spawn is None and app.config.get("TESTING"):
        raise RuntimeError("tests must set app.config['SYNC_SPAWN']")
    if spawn is None:
        def spawn(target):
            threading.Thread(target=target, name="gp-sync",
                             daemon=True).start()
    spawn(work)


def run_sync(source_key=grants_gov.SOURCE_KEY, fetcher=None, sleep=time.sleep,
             full_sweep=True, detail_cap=None, drain_budget=None, run_id=None):
    """Run one Grants.gov sync. Returns the finished sync_runs row.

    This is the app's explicit online step — nothing else touches the
    network. `fetcher`/`sleep`/`drain_budget` are injectable so the suite
    runs offline against recorded fixtures. Claims the run itself unless
    `run_id` names a slot start_sync already claimed; a returned row still
    'running' means the claim was refused and this call did nothing.
    """
    fetcher = fetcher or grants_gov.http_fetch
    detail_cap = spec.SYNC_DETAIL_MAX_PER_RUN if detail_cap is None else detail_cap
    drain_budget = spec.SYNC_DRAIN_BUDGET if drain_budget is None else drain_budget
    source = source_by_key(source_key)
    if run_id is None:
        run_id, live = claim_run(source_key, full_sweep)
        if run_id is None:
            return live
    try:
        _live_runs.add(run_id)
        counts = _run_grants_gov(source, fetcher, sleep, full_sweep, detail_cap,
                                 drain_budget)
    except Exception as exc:  # upstream/network failure: catalog rolled back
        database.update_row(
            "sync_runs", run_id,
            {"status": "failed", "finished_at": database.now(),
             "message": f"{type(exc).__name__}: {exc}"[:500]},
            audit_action=None)
        database.audit("sync", "sources", source["id"],
                       summary=f"sync failed for {source_key}:"
                               f" {type(exc).__name__}")
        return database.one("SELECT * FROM sync_runs WHERE id=?", (run_id,))
    finally:
        _live_runs.discard(run_id)
    database.update_row("sync_runs", run_id,
                        {"status": "ok", "finished_at": database.now(),
                         **counts}, audit_action=None)
    database.update_row("sources", source["id"],
                        {"last_sync_at": database.now()}, audit_action=None)
    database.audit(
        "sync", "sources", source["id"],
        summary=f"sync ok for {source_key}: +{counts['added']}"
                f" ~{counts['updated']} closed {counts['closed']}"
                f" quarantined {counts['quarantined']}"
                + (f" [{counts['message']}]" if counts["message"] else ""))
    return database.one("SELECT * FROM sync_runs WHERE id=?", (run_id,))


def _drain_backlog(source_id, record_ids, fetcher, sleep, stamp, batch_size,
                   budget, shifts=None):
    """Clear the detail backlog phase 3 deferred, in fetch-then-write batches.

    Deferring it to "the next run" meant a human pressed Sync again — several
    times, after a first sync — to finish enriching the catalog. Draining here
    is safe because the sweep is committed and detail writes are idempotent:
    each batch fetches outside any lock and commits on its own, so the lock is
    taken in short bursts and a failed batch costs the run its remaining
    enrichment, not its catalog changes. Returns (applied, error); `budget`
    seconds bounds it, leftovers are still reported as deferred."""
    deadline = time.monotonic() + budget
    batch_size = max(1, batch_size)
    done = 0
    while done < len(record_ids) and time.monotonic() < deadline:
        batch = []
        try:
            for record_id in record_ids[done:done + batch_size]:
                sleep(spec.SYNC_REQUEST_PAUSE)
                batch.append((record_id, *grants_gov.normalize_detail(
                    grants_gov.fetch_detail(fetcher, record_id))))
        except Exception as exc:
            return done, f"{type(exc).__name__}: {exc}"[:200]
        with database.transaction():
            for record_id, fields, org_types in batch:
                upsert_opportunity(source_id,
                                   {"source_record_id": record_id, **fields},
                                   org_types=org_types, stamp=stamp,
                                   shifts=shifts)
                mark_detail_synced(source_id, record_id, stamp)
        done += len(batch)
    return done, None


def _run_grants_gov(source, fetcher, sleep, full_sweep, detail_cap,
                    drain_budget):
    """Fetch first, write last: phases 1-3 touch the network and hold no lock;
    phase 4 is the run's only write transaction and touches no network. Phase 5
    then drains whatever detail backlog is left, batch by batch."""
    stamp, source_id = database.now(), source["id"]

    # 1. Page the sweep into memory. Paced by sleep(), so never under a lock.
    quarantined = 0
    seen, records = set(), []
    for hit in grants_gov.sweep(fetcher, sleep):
        fields = grants_gov.normalize_hit(hit)
        if fields is None:
            quarantined += 1
            continue
        record_id = fields["source_record_id"]
        if record_id in seen:  # upstream duplicate within one sweep
            continue
        seen.add(record_id)
        records.append(fields)

    # 2. Plan against the catalog with one read, not a SELECT per hit: what
    # needs writing, and what still owes a detail fetch.
    existing = {r["source_record_id"]: r for r in database.query(
        "SELECT * FROM opportunities WHERE source_id=?", (source_id,))}
    writes, need_detail = [], []
    for fields in records:
        row = existing.get(fields["source_record_id"])
        _, outcome = _diff(row, fields, shallow=True)
        if outcome != "unchanged":
            writes.append(fields)
        if outcome != "unchanged" or row["detail_synced_at"] is None:
            need_detail.append(fields["source_record_id"])
    del existing

    # 3. Buffer every detail payload — one ~1.1s pause plus one HTTP round
    # trip each — before any write lock exists to be held.
    details = []
    for record_id in need_detail[:detail_cap]:
        sleep(spec.SYNC_REQUEST_PAUSE)
        details.append((record_id, *grants_gov.normalize_detail(
            grants_gov.fetch_detail(fetcher, record_id))))

    # 4. Apply the whole run atomically. Counts come from the writes actually
    # made here, so sync_runs still reports exactly what landed.
    added, updated, shifts = 0, 0, []
    with database.transaction():
        for fields in writes:
            outcome = upsert_opportunity(source_id, fields, stamp=stamp,
                                         shallow=True, shifts=shifts)
            if outcome == "added":
                added += 1
            elif outcome == "updated":
                updated += 1
        _stage_seen(seen)
        _bump_last_seen(source_id, stamp)
        closed = close_vanished(source_id) if full_sweep else 0
        for record_id, fields, org_types in details:
            upsert_opportunity(source_id,
                               {"source_record_id": record_id, **fields},
                               org_types=org_types, stamp=stamp, shifts=shifts)
            mark_detail_synced(source_id, record_id, stamp)
    # 5. Drain the rest of the backlog inside this run.
    backlog = need_detail[detail_cap:]
    drained, error = _drain_backlog(source_id, backlog, fetcher, sleep, stamp,
                                    detail_cap, drain_budget, shifts)
    # 6. Reconcile the work a moved deadline invalidated: outside every write above, on committed
    # data, with no network left to wait on — so it adds nothing to the lock the sweep held, and a
    # run where no deadline moved skips it without issuing a statement.
    # Deliberately still inside run_sync's try/except: the catalog writes have committed, but a
    # reconcile failure here leaves checklist due dates stale against a deadline that just moved, so
    # the run is meant to surface as 'failed' — a visible prompt for a human to sync again and
    # recompute them — rather than report 'ok' over a half-applied change.
    reconciled = pipeline.reconcile_due_dates(shifts) if shifts else 0
    notes = ([f"{len(backlog) - drained} detail fetch(es) deferred to the next"
              " run"] if len(backlog) > drained else [])
    if reconciled:
        notes.append(f"{reconciled} checklist due date(s) recomputed from"
                     " moved deadlines")
    if error:
        notes.append(f"detail backlog stopped early: {error}")
    return {"added": added, "updated": updated, "closed": closed,
            "quarantined": quarantined, "message": "; ".join(notes) or None}
