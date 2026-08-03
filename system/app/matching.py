"""Fit scoring: deterministic, explainable, unit-tested.

score(profile, opportunity, eligible_org_types) -> (0..100, reasons). Five
dimensions, fixed weights; every point is traceable to a stated reason, so
the ranked list can say *why* ("matched: nonprofit ✓, Ohio ✓, food ✓").
Partial credit where the catalog record is silent — unknown is not a no.
"""

from datetime import date

from . import db as database
from . import profiles, spec

WEIGHTS = {"org_type": 30, "geography": 25, "focus": 25, "amount": 10,
           "deadline": 10}
MIN_PREP_DAYS = 14   # a deadline closer than this is barely feasible
TIGHT_PREP_DAYS = 7  # ...and closer than this scores nothing


def score(profile, opp, eligible_org_types):
    """(score, reasons) for one grantee profile x one opportunity."""
    total, reasons = 0, []

    if not eligible_org_types:
        total += WEIGHTS["org_type"] // 3
        reasons.append("eligibility not stated — check the source listing")
    elif profile.get("org_type") in eligible_org_types:
        total += WEIGHTS["org_type"]
        reasons.append(
            f"eligible: {spec.OPTION_LABELS[profile['org_type']]} ✓")
    elif not profile.get("org_type"):
        total += WEIGHTS["org_type"] // 3
        reasons.append("add your organization type to confirm eligibility")
    else:
        reasons.append("organization type not in the eligible list ✗")

    geos = set(profile.get("geographies") or [])
    home = profile.get("state")
    if opp["geography"] == "US":
        total += WEIGHTS["geography"] - 5
        reasons.append("national opportunity ✓")
    elif opp["geography"] in geos or opp["geography"] == home:
        total += WEIGHTS["geography"]
        reasons.append(f"{opp['geography']} ✓")
    elif not geos and not home:
        reasons.append("add geographies served to match state programs")
    else:
        reasons.append(f"outside your geographies ({opp['geography']}) ✗")

    focus = set(profile.get("focus_areas") or [])
    if opp["category"] in focus:
        total += WEIGHTS["focus"]
        reasons.append(f"{spec.OPTION_LABELS[opp['category']]} ✓")
    elif opp["category"] == "other" or not focus:
        total += WEIGHTS["focus"] // 5
        reasons.append("focus match unknown")
    else:
        reasons.append(
            f"outside your focus areas ({spec.OPTION_LABELS[opp['category']]})")

    band = profile.get("capacity_band")
    floor, ceiling = opp["amount_floor"], opp["amount_ceiling"]
    if band and (floor is not None or ceiling is not None):
        lo, hi = spec.AMOUNT_BAND_RANGE[band]
        overlap = ((ceiling is None or ceiling >= lo)
                   and (hi is None or floor is None or floor <= hi))
        if overlap:
            total += WEIGHTS["amount"]
            reasons.append("award size fits your capacity ✓")
        else:
            reasons.append("award size outside your capacity band")
    else:
        total += WEIGHTS["amount"] // 2
        reasons.append("award size fit unknown")

    close = opp["close_date"]
    if close is None:
        total += WEIGHTS["deadline"] // 2
        reasons.append("no deadline posted")
    else:
        days = (date.fromisoformat(close) - date.today()).days
        if days >= MIN_PREP_DAYS:
            total += WEIGHTS["deadline"]
            reasons.append(f"{days} days to prepare ✓")
        elif days >= TIGHT_PREP_DAYS:
            total += WEIGHTS["deadline"] // 2
            reasons.append(f"tight deadline ({days} days)")
        elif days >= 0:
            reasons.append(f"deadline in {days} day(s) — barely feasible")
        else:
            reasons.append("deadline passed")

    return total, reasons


# "Available" means an open status AND a deadline that has not gone by. A
# NULL close_date is *no deadline posted*, not an expired one — those stay.
_OPEN_WHERE = ("o.status IN ({marks}) AND (o.close_date IS NULL OR"
               " o.close_date >= ?)")


def open_catalog():
    """(opportunities, org_types) read once and shared across clients.

    Two queries total, both restricted to the same open set — scoring many
    clients costs one catalog read, not one per client.
    """
    marks = ",".join("?" * len(spec.OPP_OPEN_STATUSES))
    where = _OPEN_WHERE.format(marks=marks)
    args = (*spec.OPP_OPEN_STATUSES, database.today())
    opps = database.query(
        "SELECT o.*, s.source_name FROM opportunities o JOIN sources s ON"
        f" s.id=o.source_id WHERE {where}", args)
    types = {}
    for row in database.query(
            "SELECT t.opportunity_id, t.org_type FROM opportunity_org_types t"
            f" JOIN opportunities o ON o.id=t.opportunity_id WHERE {where}",
            args):
        types.setdefault(row["opportunity_id"], set()).add(row["org_type"])
    return opps, types


def rank(profile, opps, types, min_score=0):
    """Score one profile against a preloaded catalog.

    Deterministic order: score desc, deadline soonest, id.
    """
    ranked = []
    for opp in opps:
        value, reasons = score(profile, opp, types.get(opp["id"], set()))
        if value >= min_score:
            ranked.append({"opp": opp, "score": value, "reasons": reasons})
    ranked.sort(key=lambda m: (-m["score"],
                               m["opp"]["close_date"] is None,
                               m["opp"]["close_date"] or "",
                               m["opp"]["id"]))
    return ranked


def matches_for_client(client_id, min_score=0):
    """Ranked open opportunities for one client: the 'Available for you'
    list. Deterministic order: score desc, deadline soonest, id."""
    profile = profiles.load(client_id)
    if profile is None:
        return None, []
    opps, types = open_catalog()
    return profile, rank(profile, opps, types, min_score)


def matches_for_clients(client_ids, min_score=0):
    """{client_id: ranked} for many clients off a single catalog read.

    The batch form of matches_for_client: same scores, same reasons, same
    order. Unknown client ids are skipped.
    """
    opps, types = open_catalog()
    out = {}
    for client_id in client_ids:
        profile = profiles.load(client_id)
        if profile is not None:
            out[client_id] = rank(profile, opps, types, min_score)
    return out
