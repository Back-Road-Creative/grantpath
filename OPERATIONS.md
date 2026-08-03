# GrantPath — Operations

Everything an operator needs to run a real install: upgrades, the CLI, backups,
scheduled sync, and the online steps. The [README](README.md) covers setup, the
demo, and the make targets; this file is the manual behind them.

## Upgrading an existing database

A schema change ships as a numbered script in `system/app/migrations/`, and the
app applies any script newer than the database's recorded version on the next
start — no reset, no data loss. `schema.sql` stays the source of truth for fresh
installs, which are stamped at the current version rather than replayed. Check a
database's version with `sqlite3 system/instance/grantpath.sqlite3 'PRAGMA
user_version'`; the convention for adding a migration is in
`system/app/migrations/README.md`.

## Operator commands (a real install, no demo data)

`bash setup.sh --admin` is the real-install path: an empty database plus one
prompted-for admin account, no demo rows; on an existing install it just adds
another admin. The commands directly, from `system/`:

| Command | What it does |
|---|---|
| `flask --app app create-user [--role ROLE] [--client-code CODE]` | Create an account; username, name, and email are prompted for if not passed. |
| `flask --app app reset-password <username>` | Set a new password for an existing account. |
| `flask --app app reseed-demo` | Re-date the demo pack in place so a demo can be replayed. |
| `flask --app app backup [--out FILE]` | Write a timestamped copy of the database; safe while the app is running. |
| `flask --app app reports export-all <dir> [--force]` | Write R1–R5 as CSV *and* Markdown plus every generated document into `<dir>`. |
| `flask --app app reports digest [--days N]` | Print what falls due and what is newly available in the next/last N days (default 14). Built for cron. |
| `flask --app app opportunities import-csv <source_key> <file.csv> [--commit]` | Import a CSV pack into an existing CSV source; dry run unless `--commit`. |

The password is always prompted for, never an argument — argv shows up in shell
history and in the process table — and is held to the same 8-character minimum
as the admin user form. Client roles need `--client-code` and internal roles
refuse it; every command audits itself with no actor and "via CLI".

`export-all` writes byte-for-byte the files the Reports screen downloads.
**It always dumps every client's data into one directory** — there is no
per-client mode, because that already exists: a grantee logs in and downloads
R1–R4 scoped to themselves. It says what it is on stdout and in the
`MANIFEST.txt` it writes, so a full dump can never be mistaken for anything
smaller; guard the output like the database itself. The directory is created if
missing and a non-empty one is refused unless `--force`, so a previous export
is never silently overwritten. Each export drops its own `.gitignore`: grantee
data cannot be committed even from inside a repository.

`digest` is the cron half, in two sections: **deadlines** (what falls due in the
window) and **fresh matches** (open opportunities scoring at least the dashboard
highlight, first seen inside the window and not yet shortlisted — the same
"what's new" the dashboard shows, delivered without opening it). It prints
**nothing at all** when both are empty, so a nightly job mails only when there is
something to say, and exits 0 either way — "nothing to report" is normal, not a
failure, and must not page anyone. Non-zero means a real error. It covers the
whole portfolio: mail it to an operator.

`reseed-demo` touches only `demo_pack` opportunities, re-dating them in place —
nothing is deleted, so work done during a demo survives. Seeded clients, users,
and applications are *not* re-seeded: nothing marks them as demo rows, and
guessing would overwrite real work (`bash setup.sh --reset-db` is the slate).

## Backups

`make backup` (or the command above) writes
`system/instance/backups/grantpath-20260721T143012Z.sqlite3` — the UTC stamp
every other timestamp uses, minus the colons, so names sort chronologically and
are safe in a shell and on Windows.

**Do not back up by copying the database file.** The app runs SQLite in WAL
mode, so a recent commit can still live in the `grantpath.sqlite3-wal` sidecar:
`cp` of the database alone can silently lose the newest rows, and copying the
set while the app is running can tear a write in half. `backup` uses sqlite3's
online backup API instead, which reads through the WAL under a read
transaction — the file it writes holds every committed row, no uncommitted one,
and no sidecar of its own. That is why it is safe to run against a live app.

To restore, stop the app and copy a backup over `system/instance/grantpath.sqlite3`,
deleting any `-wal`/`-shm` sidecars next to it first.

Backups land inside `system/instance/`, which `.gitignore` already excludes — a
backup contains every grantee record, so it must never become committable.

Nothing is ever overwritten. Two backups in the same second get a `-2` suffix
rather than one replacing the other, so repeat runs are safe. `--out` (or
`make backup OUT=/media/usb/gp.sqlite3`) writes somewhere specific and *errors*
if that file exists — a path you named is never quietly written past. Use it to
copy onto removable media: a backup on the same disk as the original is not yet
a backup.

## Scheduled sync

`flask --app app sync` runs in the foreground and **exits non-zero on anything
but a completed `ok` run** — a network failure, a bad upstream envelope, or a
refusal because another sync holds the run slot — so schedule it where that
exit code is seen, not swallowed. `crontab -e`:

```cron
MAILTO=ops@example.org
30 2 * * *   cd /srv/grantpath/system && .venv/bin/flask --app app sync || echo "GrantPath full sync FAILED ($?)"
0 8-18 * * * cd /srv/grantpath/system && .venv/bin/flask --app app sync --quick || echo "GrantPath quick sync FAILED ($?)"
```

Or a systemd timer, where `Type=oneshot` turns that exit code into a unit that
`systemctl list-units --failed` reports — write both files, then `systemctl
enable --now grantpath-sync.timer`:

```ini
# /etc/systemd/system/grantpath-sync.service
[Service]
Type=oneshot
WorkingDirectory=/srv/grantpath/system
ExecStart=/srv/grantpath/system/.venv/bin/flask --app app sync
# /etc/systemd/system/grantpath-sync.timer
[Timer]
OnCalendar=*-*-* 02:30:00
Persistent=true
[Install]
WantedBy=timers.target
```

`--quick` sweeps only what was posted since the last **successful** sync
(upstream's `dateRange` filter: posted date only, fixed buckets out to 8 weeks).
It **never closes anything** — absence from a filtered result set is no evidence
an opportunity ended — and sweeps fully when no bucket covers the gap, so keep a
nightly full sweep. A catalog unsynced for over a week is bannered on the
dashboard, so a dead timer surfaces where the work happens rather than nowhere.

## The online steps (everything else is offline)

- **Sources → Sync now** (or `.venv/bin/flask --app app sync`): refreshes
  the federal catalog from the public Grants.gov API. This product uses the
  Grants.gov API but is not endorsed or certified by the U.S. Department of
  Health and Human Services.
- **Profile → Prefill from EIN**: one lookup against the public ProPublica
  Nonprofit Explorer; nothing saves until reviewed.
- **Optional AI assist** (`flask assist <app-id> <doc-type>`): local `claude`
  CLI only, off by default (`GRANTPATH_AI_ASSIST=1`), output lands as DRAFT
  behind a review banner. With the flag on a document screen also grows a
  **Request an AI draft** button (consultants and admins) that only queues the
  ask; `flask assist --pending` drains that queue — the form to cron, safe
  beside a copy of itself, and it records a per-item failure on the document
  screen rather than aborting. The app is complete without it.
