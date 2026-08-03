#!/usr/bin/env bash
# Start GrantPath: bash run.sh  ->  http://127.0.0.1:5001
# Set GRANTPATH_DEBUG=1 for Flask's auto-reloader (off by default).
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  echo "No virtualenv found at system/.venv." >&2
  echo "Run setup first:  bash setup.sh" >&2
  exit 1
fi

exec .venv/bin/python run.py
