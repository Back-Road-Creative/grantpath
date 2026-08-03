# Migrations

`schema.sql` stays the source of truth for **fresh installs**. These scripts
exist only to carry an **existing operator database** — one with real data in
it — forward to that same shape without dropping anything.

Version 0 is the baseline: `schema.sql` as of the day migrations were
introduced. Shipped so far:

| Version | File | Carries |
| --- | --- | --- |
| 1 | `001_audit_entity_type_index.sql` | `idx_audit_entity_type` on `audit_log(entity_type)` |
| 2 | `002_narrow_fts_update_trigger.sql` | `opportunities_fts_au` scoped to `UPDATE OF title, synopsis, funder_name` |
| 3 | `003_assist_requests_queue.sql` | `assist_requests` + `idx_assist_live`, the queue behind "Request an AI draft" |
| 4 | `004_provenance_columns.sql` | `checklist_items.template_key` / `due_date_source` / `due_date_edited_at`, `opportunities.closed_reason`, `generated_documents.provenance`, `sync_runs.owner_pid` / `owner_host` |
| 5 | `005_widen_sync_status_for_abandoned.sql` | `sync_runs.status` accepts `'abandoned'` (a reaped dead-process run) — the table is rebuilt to widen the `CHECK`, since SQLite can't `ALTER` one |

## Adding one

Every schema change is two edits, made together:

1. Edit `schema.sql` so a fresh install gets the new shape directly.
2. Add `NNN_short_description.sql` here that turns the *previous* shape into
   the new one.

Number `NNN` with three digits, one higher than the highest file present
(`001`, `002`, ...). Numbers are unique and never reused or renumbered — the
number *is* the version an upgraded database gets stamped with, and reusing one
means a database that already ran it silently skips the new script. Two
branches that both add `001` must be reconciled by renumbering the one that
lands second, before merge.

## How they run

`db.apply_migrations()` reads SQLite's `PRAGMA user_version` and applies every
file numbered above it, oldest first. Each file runs inside its own
`BEGIN IMMEDIATE ... COMMIT` together with its version stamp, so a failed
migration rolls back whole and leaves the version untouched — fix and re-run.

It fires once per database per process, on the first connection opened to it
(`db.get_db()`), so a plain app restart is enough to upgrade. A brand-new
database is stamped at the latest version by `db.init_db()` instead of being
replayed, so new installs never run these files at all.

## Rules for the SQL itself

- **No transaction control.** No `BEGIN`, `COMMIT`, or `ROLLBACK` — the runner
  supplies them. `savepoint` is fine.
- **Written once, frozen.** Never edit a migration that may already have run
  somewhere. Correct it with a new, higher-numbered file.
- **No `{}` templating.** Unlike `schema.sql`, these files are executed
  verbatim; braces are never substituted. Write enum lists out literally, at
  the values current when the migration was written. Widening one later is a
  new migration, not an edit to an old one.
- **Foreign keys are on** and cannot be turned off mid-transaction. A
  table-rebuild migration must order its steps to keep references valid.
- **Idempotent where cheap** (`CREATE INDEX IF NOT EXISTS`, `DROP ... IF
  EXISTS`) — it costs nothing and makes a half-finished manual recovery safe.

## Checking a database

```bash
sqlite3 instance/grantpath.sqlite3 'PRAGMA user_version'
```
