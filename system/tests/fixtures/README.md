# Recorded API fixtures (Phase 0b — contract pinned 2026-07-21)

The test suite runs entirely offline against these. The two Grants.gov files
are live responses captured once; **the two ProPublica files are synthetic** —
see the policy below. Re-record deliberately (same requests, below) when the
upstream contract changes — never inside CI.

`make rerecord-fixtures` re-issues these requests through the app's own
`http_fetch` functions and prints the key paths that appeared or vanished
versus the stored JSON (values are ignored — listings change daily, shapes do
not). It exits non-zero on drift. It is the only target that touches the
network, it refuses to run without `--live`, and nothing else depends on it:
`make test` and CI never reach it. Add `ARGS="--write"` to overwrite the
stored files once the drift is understood, then update this document —
`--write` refuses the two synthetic ProPublica files, which are hand-edited.

## Grants.gov (federal opportunities)

Both endpoints are public JSON POST, **no API key**. The classic API
publishes **no numeric rate limits** (its terms say use "may be subject to
certain limitations"); the often-quoted 60/min + 10,000/day figure belongs to
the separate, keyed Simpler.Grants.gov API — do not conflate them (verified
2026-07-21). Our sync paces itself (~1 req/sec) as voluntary politeness.
Terms require the notice "This product uses the Grants.gov API but is not
endorsed or certified by the U.S. Department of Health and Human Services"
(shown on the Sources screen).

**Three edits were made to the recorded bytes before they were committed** —
the same three the sibling `grantsgov-client` applies to its copies of these
two files, which are value-for-value identical to these:

1. the per-response JWT in each envelope's `token` field is **blanked**. It is
   an anonymous session token from a keyless public endpoint, not a
   credential of ours, but a live one still has no business in a committed
   file.
2. the agency contact block is **replaced** with a generic office and
   `grants@example.gov` (`agencyContactDesc`, `agencyContactEmail`,
   `agencyContactPhone`, `agencyPhone`, `opportunityPkgs[].contactInfo`, and
   `publisherUid` → `0`). A named individual's direct e-mail and direct phone
   are public record; republishing them in a permanent, searchable file is
   still not ours to do.
3. `data.opportunityHistoryDetails` — ≈40 KB of prior revisions, each
   carrying its own copy of that contact block, and not read by any code path
   in this app — is **dropped**.

Nothing else is altered: no field the connector reads changed, and the key
paths are unchanged apart from the dropped subtree. `rerecord_fixtures.py`
already counts `token` as volatile, so edits 1 and 2 are invisible to its
drift check; **edit 3 is not** — a live re-record will report
`data.opportunityHistoryDetails*` as *appeared*. That is expected, not drift.
Re-apply all three edits by hand after any `ARGS="--write"`.

- `search2_posted.json` — `POST https://api.grants.gov/v1/api/search2`
  body `{"rows":5,"keyword":"food security","oppStatuses":"posted"}`.
  Hits are **shallow**: `id, number, title, agency, agencyCode, openDate,
  closeDate, oppStatus, docType, cfdaList` only. Statuses: `posted /
  forecasted / closed / archived`. Paging via `startRecordNum`.
- `fetch_opportunity.json` — `POST https://api.grants.gov/v1/api/fetchOpportunity`
  body `{"opportunityId":361403}`. The rich record: `synopsis.synopsisDesc`,
  `synopsis.applicantTypes` (coded id + description), `synopsis.awardFloor`
  / `awardCeiling`, `synopsis.fundingActivityCategories`,
  `synopsis.responseDate` (deadline, format `Aug 03, 2026 12:00:00 AM EDT`),
  `synopsis.postingDate`. Sync is therefore **search-sweep → per-id detail
  fetch for new/changed ids**.

## ProPublica Nonprofit Explorer (EIN prefill) — **synthetic**

Public JSON GET, **no API key**. Both files match the shape of a real
response, but every organisation, EIN, address, filing URL and financial
figure in them is invented.

- `propublica_search.json` — shaped after `GET .../api/v2/search.json?q=riverbend`
  → `organizations[]: ein, name, city, state, ntee_code, subseccd`.
- `propublica_org.json` — shaped after `GET .../api/v2/organizations/<ein>.json`
  → `organization: name, address, city, state, ntee_code, income_amount,
  revenue_amount, asset_amount, ruling_date`, plus `filings_with_data` /
  `filings_without_data`.

Every EIN here uses the `00` prefix, which the IRS has never issued, so none of
them can collide with a real filer. The org record's revenue is deliberately
set so that it differs from the seeded client's stored revenue while landing in
the *same* capacity band, and its `ntee_code` is deliberately `null` — the
profile-refresh tests pin both of those behaviours.

### The rule

**Do not replace these with a recording of a real organisation.** An EIN is a
public identifier, but a checked-in one turns a test fixture into a permanent,
searchable record of somebody's finances. This applies to the search results
too, not just the org record.

Re-record deliberately means: issue the request by hand, read the live shape,
then **hand-edit the synthetic file** to match it. `tools/rerecord_fixtures.py`
enforces this — it names no organisation to re-fetch (`--propublica-ein` has no
default), and `--write` refuses these two files outright.

All fetched content is untrusted data: connectors sanitize and plain-text
render it; nothing from these payloads is executed or followed.
