"""Grantee profile loading and completeness.

The profile is the matching engine's input: scalar columns on clients plus
the three option join-tables. Completeness counts the facts that unlock
matching dimensions — the meter pulls the user through setup instead of a
wall of fields.
"""

from . import db as database
from . import spec


# The three option join-tables read as one query. Each arm labels its rows
# with the profile key they belong to, and ORDER BY sorts the whole compound
# result — so each list still comes out sorted by its own value, exactly as
# three separate ORDER BY queries produced.
_OPTIONS_SQL = (
    "SELECT 'focus_areas' k, focus_area v FROM client_focus_areas"
    " WHERE client_id=?"
    " UNION ALL SELECT 'geographies', geography FROM client_geographies"
    " WHERE client_id=?"
    " UNION ALL SELECT 'certifications', certification"
    " FROM client_certifications WHERE client_id=? ORDER BY k, v")


def load(client_id, row=None):
    """Profile dict for one client: row fields + option lists.

    `row` takes the clients row a caller already holds (scope.client_or_404
    has just fetched it) instead of reading it again.
    """
    if row is None:
        row = database.one("SELECT * FROM clients WHERE id=?", (client_id,))
        if row is None:
            return None
    profile = dict(row)
    profile["focus_areas"], profile["geographies"] = [], []
    profile["certifications"] = []
    for option in database.query(_OPTIONS_SQL, (client_id,) * 3):
        profile[option["k"]].append(option["v"])
    return profile


def completeness(profile):
    """(done, total, missing_labels) over spec.PROFILE_FACTS."""
    missing = [label for key, label in spec.PROFILE_FACTS
               if not profile.get(key)]
    total = len(spec.PROFILE_FACTS)
    return total - len(missing), total, missing


def save_options(client_id, table, column, values):
    """Replace one option join-table's rows for a client."""
    database.execute(f"DELETE FROM {table} WHERE client_id=?",  # noqa: S608
                     (client_id,))
    for value in values:
        database.execute(f"INSERT INTO {table} VALUES (?,?)",  # noqa: S608
                         (client_id, value))


# --- Registry refresh: join-table options -----------------------------------
# The scalar EIN refresh (propublica.diff_profile) proposes changes to columns
# on the clients row. These are the *option* join-tables the same refresh can
# propose ADDING to, and where each table's upstream value comes from in a
# ProPublica lookup dict:
#   focus_areas  <- focus_area  (NTEE major-group letter -> focus, spec map)
#   geographies  <- state       (the org's home state, validated GEOGRAPHIES)
# certifications is deliberately absent: nothing in the nonprofit registry
# attests SAM.gov/UEI, state charitable registration, single-audit readiness or
# a fiscal sponsor, so that table has no reliable upstream and is never touched.
OPTION_SOURCES = [
    {"key": "focus_areas", "table": "client_focus_areas",
     "column": "focus_area", "source": "focus_area", "label": "Focus area",
     "allowed": spec.FOCUS_AREA_KEYS},
    {"key": "geographies", "table": "client_geographies",
     "column": "geography", "source": "state", "label": "Geography served",
     "allowed": spec.GEOGRAPHIES},
]
_OPTION_BY_KEY = {o["key"]: o for o in OPTION_SOURCES}


def option_drift(profile, fresh):
    """[(key, value, checked)] upstream options worth offering to add.

    Mirrors the scalar refresh discipline: a blank/absent upstream value is
    never a difference (a gap in the registry must not propose a change), and a
    value already on the profile is not re-offered. `checked` is the default
    tick — filling an empty list is the safe default (ticked); adding to a list
    the operator already curated is deliberate (unticked) — the same
    gap-vs-replace rule the scalar rows use.
    """
    drift = []
    for src in OPTION_SOURCES:
        value = (fresh.get(src["source"]) or "").strip() or None
        current = profile.get(src["key"]) or []
        if value and value not in current:
            drift.append((src["key"], value, not current))
    return drift


def parse_option_adds(ticked):
    """Group ticked 'opt:<key>:<value>' checkboxes into {key: [values]}.

    The upstream and the form are untrusted: a value survives only if <key>
    names a real option source and <value> is a valid option for it, so a
    tampered or stale checkbox can neither invent a join-table (certifications
    included) nor inject an unknown code.
    """
    adds = {}
    for name in ticked:
        parts = name.split(":", 2)
        if len(parts) != 3 or parts[0] != "opt":
            continue
        _, key, value = parts
        src = _OPTION_BY_KEY.get(key)
        if src and value in src["allowed"] and value not in adds.get(key, []):
            adds.setdefault(key, []).append(value)
    return adds


def apply_option_adds(client_id, profile, adds):
    """Union confirmed option adds onto the client's stored lists; return the
    number of values actually added.

    save_options replaces a whole join-table, so we write the union of the
    stored values and the confirmed adds — a refresh only ever adds, and never
    drops an option the operator already curated.
    """
    added = 0
    for key, values in adds.items():
        src = _OPTION_BY_KEY[key]
        current = profile.get(key) or []
        new = [v for v in values if v not in current]
        if new:
            save_options(client_id, src["table"], src["column"],
                         sorted(current + new))
            added += len(new)
    return added
