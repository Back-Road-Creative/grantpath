#!/usr/bin/env bash
# GrantPath setup. One command: bash setup.sh
# Re-run safe. `bash setup.sh --reset-db` recreates + reseeds the database only.
# `bash setup.sh --admin` is the real install: no demo data, one prompted admin.
set -euo pipefail
cd "$(dirname "$0")"

reset_db=""
admin=""
if [ "${1:-}" = "--reset-db" ]; then
  reset_db=1
elif [ "${1:-}" = "--admin" ]; then
  admin=1
elif [ -n "${1:-}" ]; then
  echo "Unknown option: $1" >&2
  echo "Usage: bash setup.sh [--reset-db | --admin]" >&2
  exit 2
fi

# GrantPath targets Python 3.10+. Fail early with a clear message rather than
# deep inside a dependency install if the interpreter is too old.
python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    sys.exit(
        "GrantPath requires Python 3.10 or newer; found "
        f"{sys.version_info.major}.{sys.version_info.minor}. "
        "Install a newer Python and re-run: bash setup.sh"
    )
PY

if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
# The pip bundled with the venv is used as-is: upgrading it on every run costs a
# network round trip even when nothing changed, and requirements.txt is pinned.
#
# Dependencies are reinstalled only when requirements.txt actually changes. The
# stamp lives inside .venv/ (gitignored) so it disappears with the venv itself.
requirements_hash="$(python3 -c \
  'import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' \
  requirements.txt)"
requirements_stamp=".venv/.requirements.sha256"
if [ "$(cat "$requirements_stamp" 2>/dev/null || true)" != "$requirements_hash" ]; then
  .venv/bin/pip install --quiet -r requirements.txt
  printf '%s\n' "$requirements_hash" >"$requirements_stamp"
fi

if [ -n "$reset_db" ]; then
  # The database runs in WAL mode; a stale write-ahead log or shared-memory
  # sidecar would leak old rows into the freshly created database.
  rm -f instance/grantpath.sqlite3 \
    instance/grantpath.sqlite3-wal \
    instance/grantpath.sqlite3-shm
fi

if [ ! -f instance/grantpath.sqlite3 ] || [ ! -s instance/grantpath.sqlite3 ]; then
  .venv/bin/flask --app app init-db
  [ -n "$admin" ] || .venv/bin/flask --app app seed  # --admin: no demo rows
fi
# On an existing install this is the recovery path: add an admin, change nothing.
[ -z "$admin" ] || .venv/bin/flask --app app create-user --role admin

if [ -n "$reset_db" ]; then
  echo "Database reset and reseeded."
elif [ -n "$admin" ]; then
  echo "Admin account created. Start the app with: bash run.sh"
else
  echo "Setup complete. Start the app with: bash run.sh"
  echo "Demo credentials are listed in the project README."
fi
