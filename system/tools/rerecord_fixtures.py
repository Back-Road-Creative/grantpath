"""Re-record the pinned upstream API fixtures — a developer tool, never CI.

The test suite runs entirely offline against tests/fixtures/*.json. This
script makes the four pinned requests again (the exact bodies documented in
tests/fixtures/README.md, issued through the app's own http_fetch functions so
the recorder cannot drift from how the app really calls upstream), and reports
how the live contract differs from what is stored.

    python3 tools/rerecord_fixtures.py --live          # diff only, no writes
    python3 tools/rerecord_fixtures.py --live --write  # diff, then overwrite

Only the two Grants.gov fixtures are recordings and only they can be written.
The ProPublica pair is synthetic by policy (tests/fixtures/README.md): the org
check runs only when a human passes --propublica-ein, and --write refuses both
of them, so no real organisation's record can re-enter the repository here.

It makes real network calls, so it refuses to do anything without --live, and
pytest cannot pick it up: the filename is not test_*, it lives outside tests/,
it defines no test function, and importing it does nothing. `make test` never
touches it. Exit status is 0 when the stored shape still matches, 1 when it
does not (or on an upstream failure), so it can be run by hand as a check.

Diffing compares the *shape* — the set of key paths, with list elements
collapsed to one representative — not the values. Grant listings change daily;
what matters is whether a field the connectors read has appeared or vanished.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SYSTEM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SYSTEM))

FIXTURES = SYSTEM / "tests" / "fixtures"

# The two ProPublica fixtures are SYNTHETIC by policy — see
# tests/fixtures/README.md. Their organisation, EIN, address, filing URLs and
# every financial figure are invented. This tool may shape-diff them against a
# live response, but --write must never overwrite them: every live ProPublica
# body is some real organisation's finances, and storing one here would make it
# a permanent, searchable record in this repository.
SYNTHETIC = {"propublica_org.json", "propublica_search.json"}

# name -> (kind, argument). Bodies/paths mirror tests/fixtures/README.md.
# `organizations/{ein}.json` is filled in from --propublica-ein, which has no
# default on purpose: nothing checked in here names a real organisation to go
# and re-fetch, so the org check is skipped unless a human supplies one.
PINNED = {
    "search2_posted.json": ("grants_gov", ("search2", {
        "rows": 5, "keyword": "food security", "oppStatuses": "posted"})),
    "fetch_opportunity.json": ("grants_gov", ("fetchOpportunity", {
        "opportunityId": 361403})),
    "propublica_search.json": ("propublica", ("search.json?q=riverbend",)),
    "propublica_org.json": ("propublica", ("organizations/{ein}.json",)),
}

# Per-response noise that changes on every call and pins nothing.
VOLATILE = {"token", "accessKey"}


def shape(value, prefix=""):
    """Set of dotted key paths; every list collapses to its first element."""
    paths = set()
    if isinstance(value, dict):
        for key, sub in value.items():
            if key in VOLATILE:
                continue
            path = f"{prefix}.{key}" if prefix else key
            paths.add(path)
            paths |= shape(sub, path)
    elif isinstance(value, list) and value:
        paths |= shape(value[0], f"{prefix}[]")
    return paths


def fetch(kind, args):
    from app import grants_gov, propublica
    return (grants_gov.http_fetch(*args) if kind == "grants_gov"
            else propublica.http_fetch(*args))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", action="store_true",
                    help="required: makes real network calls to upstream")
    ap.add_argument("--write", action="store_true",
                    help="overwrite the stored fixtures with the live bodies"
                         " (never the synthetic ProPublica ones)")
    ap.add_argument("--propublica-ein", metavar="EIN",
                    help="EIN to shape-check the ProPublica org connector"
                         " against. No default: the stored fixture is"
                         " synthetic and names no real organisation, so this"
                         " check is skipped unless you pass one.")
    args = ap.parse_args()
    if not args.live:
        print("Refusing to run: this tool calls live upstream APIs."
              " Re-run with --live when you mean it.")
        return 2

    changed = False
    for name, (kind, call) in PINNED.items():
        path = FIXTURES / name
        if "{ein}" in call[0]:
            if not args.propublica_ein:
                print(f"{name}: SKIPPED — synthetic fixture, no organisation"
                      " pinned. Pass --propublica-ein EIN to shape-check it.")
                continue
            call = (call[0].format(ein=args.propublica_ein), *call[1:])
        stored = json.loads(path.read_text())
        try:
            live = fetch(kind, call)
        except Exception as exc:
            print(f"{name}: FETCH FAILED — {type(exc).__name__}: {exc}")
            changed = True
            continue
        gone = sorted(shape(stored) - shape(live))
        new = sorted(shape(live) - shape(stored))
        if gone or new:
            changed = True
            print(f"{name}: CONTRACT CHANGED")
            for p in gone:
                print(f"  - {p}")
            for p in new:
                print(f"  + {p}")
        else:
            print(f"{name}: unchanged shape")
        if args.write:
            if name in SYNTHETIC:
                print(f"  REFUSED to write {name}: it is synthetic by policy"
                      " (tests/fixtures/README.md). A live body here would"
                      " publish a real organisation's finances. Hand-edit the"
                      " synthetic fixture to match the new shape instead.")
                continue
            path.write_text(json.dumps(live, indent=1), encoding="utf-8")
            print(f"  wrote {path.relative_to(SYSTEM)}")
    if changed and not args.write:
        print("\nContract drift above. Re-read tests/fixtures/README.md,"
              " then re-run with --write and update the README.")
    return 1 if changed else 0


if __name__ == "__main__":
    raise SystemExit(main())
