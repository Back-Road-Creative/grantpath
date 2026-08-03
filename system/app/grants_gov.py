"""Grants.gov connector: search-sweep + per-id detail fetch, normalization.

The search2 endpoint returns shallow hits (title, agency, dates, status); the
rich record (synopsis, eligibility, amounts, deadline) requires one
fetchOpportunity call per opportunity. Both are public JSON POST, no key,
with no published numeric rate limits — the sweep paces itself (~1 req/sec
politeness) and detail fetches are capped per run anyway. Contract pinned in
tests/fixtures/README.md. All fetched content is untrusted data: normalized
to plain text, never executed or followed.
"""

import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from html import unescape

from . import spec

API_BASE = "https://api.grants.gov/v1/api"
SOURCE_KEY = "grants_gov"

# A retry stays as polite as the sweep it sits inside: the first wait *is* the
# pacing pause and each later one doubles it, so a struggling upstream sees
# strictly less of us than a healthy one does.
HTTP_MAX_ATTEMPTS = 3  # one try plus two retries


class ConnectorError(Exception):
    """Upstream refused or returned a malformed envelope."""


def _retriable(exc):
    """Retry the wire, never the request: a 4xx means we asked wrongly and
    repeating it is just hammering. A 200 whose body will not parse raises
    ValueError, which never reaches here — also not retried."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500
    return True  # URLError, reset, DNS, socket timeout — transport, not us


def http_fetch(endpoint, payload, sleep=time.sleep,
               attempts=HTTP_MAX_ATTEMPTS):
    """POST one JSON request, retrying transient faults with backoff so one
    blip does not cost a ten-minute sweep. The only place the app touches the
    network — the sync engine injects a recorded-fixture fetcher in tests, and
    `sleep` is injectable so the suite never actually waits."""
    req = urllib.request.Request(  # noqa: S310 - fixed https API base, not attacker-controlled
        f"{API_BASE}/{endpoint}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
                return json.loads(resp.read().decode())
        except OSError as exc:  # HTTPError/URLError/timeout all subclass this
            if attempt == attempts - 1 or not _retriable(exc):
                raise
            sleep(spec.SYNC_REQUEST_PAUSE * 2 ** attempt)


# search2's only posted-date filter is `dateRange`: discrete "last N days"
# buckets, not an arbitrary since-date, pinned by the recorded response's
# dateRangeOptions (tests/fixtures/README.md). It filters on *posted* date only
# — an edit to an already-posted opportunity does not come back through it — so
# a quick sync supplements a full sweep, never replaces one.
DATE_RANGE_BUCKETS = (3, 7, 14, 21, 28, 35, 42, 49, 56)


def date_range_since(stamp, now=None):
    """Smallest bucket fully covering `stamp`..now, else None — never synced,
    unparseable, or a gap wider than the widest bucket, which means the caller
    owes a *full* sweep rather than a narrower one. Always rounds up: a bucket
    shorter than the gap silently skips what was posted in the rest of it."""
    try:
        seen = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    gap = ((now or datetime.now(timezone.utc))
           - seen.replace(tzinfo=timezone.utc)).total_seconds() / 86_400
    return next((str(b) for b in DATE_RANGE_BUCKETS if b >= gap), None)


def since_fetcher(fetcher, date_range):
    """Wrap a fetcher so every search2 page carries `dateRange` — the whole
    mechanism of a quick sync. Detail fetches pass through untouched; the
    caller's payload is copied, never mutated."""
    def fetch(endpoint, payload):
        if endpoint == "search2":
            payload = {**payload, "dateRange": date_range}
        return fetcher(endpoint, payload)
    return fetch


def _envelope(data, endpoint):
    if not isinstance(data, dict) or data.get("errorcode") != 0:
        raise ConnectorError(
            f"{endpoint}: upstream error "
            f"{(data or {}).get('errorcode')}: {(data or {}).get('msg')}")
    return data["data"]


def sweep(fetcher, sleep, statuses="posted|forecasted"):
    """Yield every shallow hit for the given statuses, across all pages."""
    start = 0
    while True:
        data = _envelope(fetcher("search2", {
            "rows": spec.SYNC_PAGE_ROWS, "startRecordNum": start,
            "oppStatuses": statuses, "keyword": ""}), "search2")
        hits = data.get("oppHits") or []
        yield from hits
        start += len(hits)
        if not hits or start >= data.get("hitCount", 0):
            return
        sleep(spec.SYNC_REQUEST_PAUSE)


def fetch_detail(fetcher, record_id):
    return _envelope(fetcher("fetchOpportunity",
                             {"opportunityId": int(record_id)}),
                     "fetchOpportunity")


_TAG_RE = re.compile(r"<[^>]+>")


def plain_text(value, cap=20_000):
    """Untrusted HTML-ish upstream text -> bounded plain text."""
    if not value:
        return None
    text = unescape(_TAG_RE.sub(" ", str(value)))
    return " ".join(text.split())[:cap] or None


def _date_mdy(value):
    """'06/22/2026' -> '2026-06-22' (None if absent/malformed)."""
    try:
        return datetime.strptime(value.strip(), "%m/%d/%Y").date().isoformat()
    except (AttributeError, ValueError):
        return None


def _date_verbose(value):
    """'Aug 03, 2026 12:00:00 AM EDT' -> '2026-08-03'."""
    try:
        stamp = " ".join(value.strip().split()[:3])  # drop time + zone
        return datetime.strptime(stamp, "%b %d, %Y").date().isoformat()
    except (AttributeError, ValueError):
        return None


def normalize_hit(hit):
    """Shallow search2 hit -> opportunity fields (or None to quarantine)."""
    record_id = str(hit.get("id") or "").strip()
    title = plain_text(hit.get("title"), cap=500)
    status = hit.get("oppStatus")
    if not record_id or not title or status not in spec.OPP_STATUSES:
        return None
    return {
        "source_record_id": record_id,
        "opp_number": plain_text(hit.get("number"), cap=80),
        "title": title,
        "funder_name": plain_text(hit.get("agency"), cap=200) or "Unknown",
        "open_date": _date_mdy(hit.get("openDate")),
        "close_date": _date_mdy(hit.get("closeDate")),
        "status": status,
        "raw_url": "https://www.grants.gov/search-results-detail/" + record_id,
    }


def normalize_detail(detail):
    """fetchOpportunity payload -> (fields, org_types)."""
    syn = detail.get("synopsis") or detail.get("forecast") or {}
    fields = {}
    text = plain_text(syn.get("synopsisDesc"))
    if text:
        fields["synopsis"] = text
    for key, source in (("amount_floor", "awardFloor"),
                        ("amount_ceiling", "awardCeiling")):
        try:
            fields[key] = float(syn[source])
        except (KeyError, TypeError, ValueError):
            pass
    deadline = _date_verbose(syn.get("responseDate"))
    if deadline:
        fields["close_date"] = deadline
    categories = syn.get("fundingActivityCategories") or []
    if categories:
        fields["category"] = spec.GRANTS_GOV_CATEGORY_MAP.get(
            categories[0].get("id"), "other")
    org_types = set()
    for entry in syn.get("applicantTypes") or []:
        code = str(entry.get("id", ""))
        if code == "99":  # unrestricted
            org_types.update(spec.ORG_TYPE_KEYS)
        elif code in spec.GRANTS_GOV_APPLICANT_MAP:
            org_types.add(spec.GRANTS_GOV_APPLICANT_MAP[code])
    return fields, sorted(org_types)
