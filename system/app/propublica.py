"""ProPublica Nonprofit Explorer connector: EIN lookup for profile prefill.

Public JSON GET, no key (contract pinned in tests/fixtures/README.md). The
lookup is an explicit online action — during an offline sit-down the fallback
is manual entry, with prefill offered next time the app is online. Fetched
content is untrusted data: plain-text normalized, never executed or followed.
"""

import json
import re
import time
import urllib.request

from . import spec
from .grants_gov import plain_text

API_BASE = "https://projects.propublica.org/nonprofits/api/v2"

# ProPublica's Nonprofit Explorer API is keyless and publishes no numeric rate
# limit, so the bulk refresh paces itself the same way the Grants.gov sweep
# does: ~1 request/second of voluntary politeness. One home for the interval.
REQUEST_PAUSE = spec.SYNC_REQUEST_PAUSE

# The profile columns a registry lookup is allowed to propose a change to.
# `client_name` and `mission` are deliberately absent: the registered name
# keys the client's records, and the mission statement is the consultant's
# curated prose — a scrape must never be able to overwrite either.
REFRESHABLE_FIELDS = ["org_type", "city", "state", "capacity_band",
                      "annual_revenue", "ntee_code"]


class LookupError_(Exception):
    """Upstream unreachable or EIN not found."""


def http_fetch(path):
    with urllib.request.urlopen(f"{API_BASE}/{path}", timeout=20) as resp:  # noqa: S310
        return json.loads(resp.read().decode())


def normalize_ein(raw):
    """'00-0000001' / '000000001' -> '000000001' (None if not 9 digits)."""
    digits = re.sub(r"\D", "", raw or "")
    return digits if len(digits) == 9 else None


def lookup(ein, fetcher=None):
    """EIN -> profile prefill dict (untrusted upstream, normalized)."""
    fetcher = fetcher or http_fetch
    try:
        payload = fetcher(f"organizations/{ein}.json")
    except Exception as exc:
        raise LookupError_(f"lookup failed: {type(exc).__name__}") from exc
    org = (payload or {}).get("organization") or {}
    if not org:
        raise LookupError_("no organization in response")
    ntee = (org.get("ntee_code") or "").strip().upper() or None
    focus = spec.NTEE_FOCUS_MAP.get(ntee[0]) if ntee else None
    state = (org.get("state") or "").strip().upper()
    revenue = org.get("revenue_amount") or org.get("income_amount")
    return {
        "client_name": plain_text(org.get("name"), cap=120),
        "city": plain_text(org.get("city"), cap=80),
        "state": state if state in spec.GEOGRAPHIES else None,
        "ntee_code": ntee,
        "focus_area": focus,
        "annual_revenue": float(revenue) if revenue is not None else None,
        "org_type": ("nonprofit_501c3"
                     if org.get("subsection_code") in (3, "03", "3")
                     or org.get("subseccd") in (3, "03", "3")
                     else "nonprofit_other"),
        "capacity_band": capacity_from_revenue(revenue),
    }


def _comparable(field, value):
    """Normalize one field for stored-vs-upstream comparison."""
    if field == "annual_revenue":
        try:
            return round(float(value), 2)
        except (TypeError, ValueError):
            return None
    return (value or "").strip() or None


def diff_profile(stored, fresh):
    """[(field, stored_value, upstream_value)] where the registry disagrees.

    An upstream blank is never a difference: a gap in the registry must not
    propose erasing a value the operator holds. Fields outside
    REFRESHABLE_FIELDS are not even looked at.
    """
    drift = []
    for field in REFRESHABLE_FIELDS:
        upstream = fresh.get(field)
        if _comparable(field, upstream) is None:
            continue
        old = stored[field] if field in stored.keys() else None
        if _comparable(field, old) != _comparable(field, upstream):
            drift.append((field, old, upstream))
    return drift


def scan_clients(rows, fetcher=None, sleep=time.sleep, pause=REQUEST_PAUSE):
    """Yield (row, drift, error) per client row that carries a usable EIN.

    Read-only and resilient: one client's failed lookup yields an error string
    and the scan moves on, so a single bad EIN cannot abort the pass. Requests
    are paced by `pause` seconds. `fetcher`/`sleep` are injectable so the suite
    runs offline against the recorded fixture.
    """
    calls = 0
    for row in rows:
        ein = normalize_ein(row["ein"])
        if ein is None:
            continue
        if calls:
            sleep(pause)
        calls += 1
        try:
            fresh = lookup(ein, fetcher=fetcher)
        except LookupError_ as exc:
            yield row, [], str(exc)
            continue
        yield row, diff_profile(row, fresh), None


def capacity_from_revenue(revenue):
    """Seed the capacity band from annual revenue (editable, just a default)."""
    try:
        revenue = float(revenue)
    except (TypeError, ValueError):
        return None
    for key, (lo, hi) in spec.AMOUNT_BAND_RANGE.items():
        if revenue >= lo and (hi is None or revenue < hi):
            return key
    return None
