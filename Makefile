# GrantPath — one entry point for setup, run, tests, lint, and the export
# bundle. Every target runs offline against system/.venv, which `make setup`
# creates. Plain wrappers over the scripts in system/ — no build logic here.

SYSTEM := system
VENV := $(SYSTEM)/.venv

.DEFAULT_GOAL := help
.PHONY: help setup run test lint export backup rerecord-fixtures reset-db clean

help:
	@echo "GrantPath targets:"
	@echo "  make setup     venv, dependencies, database init + demo seed"
	@echo "  make run       start the app -> http://127.0.0.1:5001"
	@echo "  make test      full pytest suite, offline"
	@echo "  make lint      ruff, when it is installed in the venv"
	@echo "  make export    rebuild the one-file offline HTML bundle"
	@echo "  make backup    timestamped database copy -> system/instance/backups/"
	@echo "  make rerecord-fixtures  ONLINE: diff pinned API fixtures vs live"
	@echo "  make reset-db  recreate and reseed the database only"
	@echo "  make clean     remove __pycache__ and .pytest_cache"

setup:
	bash $(SYSTEM)/setup.sh

run:
	bash $(SYSTEM)/run.sh

test:
	cd $(SYSTEM) && .venv/bin/pytest -q

# Lint is advisory until ruff is pinned in system/requirements.txt: report and
# succeed rather than fail a suite that has no linter to run.
lint:
	@if [ -x $(VENV)/bin/ruff ]; then \
	  cd $(SYSTEM) && .venv/bin/ruff check .; \
	else \
	  echo "ruff not installed in $(VENV) — add ruff to"; \
	  echo "$(SYSTEM)/requirements.txt and re-run: make setup"; \
	fi

# Regenerates system/dist/grantpath-package.bundle.html from the package docs.
export:
	$(VENV)/bin/python $(SYSTEM)/tools/build_export.py

# Safe to run while the app is serving: sqlite3's online backup API, not a file
# copy, which the database's WAL mode would make unsafe. Lands in
# system/instance/backups/, which .gitignore already excludes. OUT=/path/file
# writes elsewhere — e.g. removable media, since a copy on the same disk as the
# original is not yet a backup.
backup:
	cd $(SYSTEM) && .venv/bin/flask --app app backup $(if $(OUT),--out $(OUT))

# The ONLY target that touches the network, and never a dependency of another.
# Diffs the pinned upstream contract against tests/fixtures/*.json; add
# ARGS="--write" to overwrite them. `make test` and CI never reach this.
rerecord-fixtures:
	$(VENV)/bin/python $(SYSTEM)/tools/rerecord_fixtures.py --live $(ARGS)

reset-db:
	bash $(SYSTEM)/setup.sh --reset-db

clean:
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	rm -rf $(SYSTEM)/.pytest_cache .pytest_cache
