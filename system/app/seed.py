"""Demo seed data: a user in every role, two grantee clients, an offline
demo opportunity pack, and a mid-pipeline story for the 5-minute demo
(one application preparing, one awarded).

Deterministic given the run date: dates are computed relative to today so the
demo always shows live-looking deadlines. Re-runnable via
`bash setup.sh --reset-db`. Demo opportunities live under the demo_pack CSV
source, never under grants_gov — a real sync stays clean next to them.
"""

from datetime import date, timedelta

from . import db as database
from .auth import hash_password

# Demo credentials — also listed in the project README.
DEMO_USERS = [
    ("admin", "admin-demo-1", "Jordan Avery", "admin@grantpath.example",
     "admin", None),
    ("consultant", "consultant-demo-1", "Casey Morgan",
     "casey@grantpath.example", "consultant", None),
    ("grantee", "grantee-demo-1", "Ruth Ellis", "ruth@riverbend.example",
     "client_grantee", "RIVER"),
]


def run():
    """Load the whole demo dataset, or none of it.

    One transaction around the lot: the ~60 statements below would otherwise
    autocommit — and fsync — one at a time, and a failure part-way through
    (say the demo pack) would leave a half-seeded database that looks usable.
    Nested calls inside (pipeline.shortlist opens its own) join this one, and
    every caller — the `seed` CLI command and the test fixture — holds no
    transaction of its own, so this is always the outermost.
    """
    with database.transaction():
        clients = {}
        for code, name, contact, email, profile in [
            ("RIVER", "Riverbend Food Alliance", "Ruth Ellis",
             "ruth@riverbend.example",
             {"org_type": "nonprofit_501c3", "city": "Riverbend", "state": "OH",
              "capacity_band": "k25_100k", "annual_revenue": 320_000,
              "mission": "Regional food security programs for families and"
                         " seniors."}),
            ("CEDAR", "Cedar Falls Youth Collective", "Gene Holt",
             "gholt@cedarfalls.example", {}),
        ]:
            clients[code] = database.insert(
                "clients",
                {"client_name": name, "client_code": code,
                 "primary_contact_name": contact,
                 "primary_contact_email": email, **profile},
                summary=f"Client {code} registered [seed]")

        for area in ("food_nutrition", "social_services"):
            database.execute("INSERT INTO client_focus_areas VALUES (?,?)",
                             (clients["RIVER"], area))
        for geo in ("OH",):
            database.execute("INSERT INTO client_geographies VALUES (?,?)",
                             (clients["RIVER"], geo))
        database.execute("INSERT INTO client_certifications VALUES (?,?)",
                         (clients["RIVER"], "sam_uei"))

        database.insert(
            "sources",
            {"source_key": "grants_gov", "source_name": "Grants.gov (federal)",
             "kind": "api", "url": "https://api.grants.gov/v1/api"},
            summary="source grants_gov registered [seed]")

        for username, password, display, email, role, client_code in DEMO_USERS:
            database.insert(
                "users",
                {"username": username, "password_hash": hash_password(password),
                 "display_name": display, "email": email, "role": role,
                 "client_id": clients[client_code] if client_code else None},
                summary=f"user '{username}' created [seed]")

        _seed_demo_pack(clients)


def _d(days):
    return (date.today() + timedelta(days=days)).isoformat()


DEMO_OPPS = [
    # (record id, title, funder, category, geography, floor, ceiling,
    #  close in days (None = none), status, eligible org types)
    ("D1", "Community Food Resilience Grants", "Buckeye Community Fund",
     "food_nutrition", "OH", 15_000, 75_000, 25, "posted",
     ["nonprofit_501c3"]),
    ("D2", "Statewide Youth Mentoring Initiative", "Hawkeye Youth Trust",
     "education", "IA", 10_000, 40_000, 40, "posted",
     ["nonprofit_501c3", "nonprofit_other"]),
    ("D3", "Rural Health Outreach Fund", "National Rural Health Foundation",
     "health", "US", 50_000, 250_000, 60, "posted",
     ["nonprofit_501c3", "government_local"]),
    ("D4", "Main Street Revitalization", "Ohio Downtown Partnership",
     "community_dev", "OH", 100_000, 500_000, 75, "posted",
     ["government_local"]),
    ("D5", "Emergency Food Distribution Mini-Grants", "Harvest Relief Fund",
     "food_nutrition", "US", 5_000, 25_000, 12, "posted",
     ["nonprofit_501c3"]),
    ("D6", "Arts Access Mini-Grants", "Empire Arts Council", "arts", "NY",
     1_000, 10_000, 30, "posted", ["nonprofit_501c3", "individual"]),
    ("D7", "Watershed Stewardship Program", "Clearwater Conservancy",
     "environment", "US", None, None, None, "forecasted",
     ["nonprofit_501c3", "tribal"]),
    ("D8", "Summer Meals Expansion", "Buckeye Community Fund",
     "food_nutrition", "OH", 20_000, 60_000, -20, "closed",
     ["nonprofit_501c3"]),
]


def reseed_demo():
    """Re-date the demo-pack opportunities in place. Returns (updated, missing).

    Only rows identifiable as seeded *with certainty* are touched: an
    opportunity is a demo row exactly when it hangs off the `demo_pack` source
    and carries a DEMO_OPPS record id. Nothing is deleted or recreated, so
    operator work made during a demo survives. Seeded clients, users, and
    applications carry no such marker — an operator's own client is
    indistinguishable from RIVER — so they are left alone rather than matched
    by a heuristic that could overwrite real work (`setup.sh --reset-db` does).
    """
    source = database.one("SELECT id FROM sources WHERE source_key='demo_pack'")
    if source is None:
        raise LookupError("No demo pack in this database — nothing to reseed."
                          " Load one with: flask --app app seed")
    stamp = database.now()
    updated = missing = 0
    for rid, *_, close_days, status, _org_types in DEMO_OPPS:
        row = database.one(
            "SELECT id FROM opportunities WHERE source_id=? AND"
            " source_record_id=?", (source["id"], rid))
        if row is None:
            missing += 1
            continue
        # Catalog rows are never audited individually (as in the sync engine);
        # one entry for the whole run is written below.
        database.update_row(
            "opportunities", row["id"],
            {"open_date": _d(-30), "status": status, "last_seen": stamp,
             "detail_synced_at": stamp,
             "close_date": _d(close_days) if close_days is not None else None},
            audit_action=None)
        updated += 1
    database.audit("update", "sources", source["id"],
                   summary=f"demo pack re-dated via CLI ({updated} opportunities"
                           f", {missing} missing)")
    return updated, missing


def _seed_demo_pack(clients):
    from . import pipeline  # late import: pipeline pulls matching/profiles

    source_id = database.insert(
        "sources", {"source_key": "demo_pack",
                    "source_name": "Demo Pack (seeded)", "kind": "csv"},
        summary="source demo_pack registered [seed]")
    stamp = database.now()
    opp_ids = {}
    for (rid, title, funder, category, geography, floor, ceiling, close_days,
         status, org_types) in DEMO_OPPS:
        opp_ids[rid] = database.insert(
            "opportunities",
            {"source_id": source_id, "source_record_id": rid, "title": title,
             "funder_name": funder,
             "synopsis": f"{title}: demo listing seeded for the walkthrough.",
             "category": category, "geography": geography,
             "amount_floor": floor, "amount_ceiling": ceiling,
             "open_date": _d(-30),
             "close_date": _d(close_days) if close_days is not None else None,
             "status": status, "first_seen": stamp, "last_seen": stamp,
             "detail_synced_at": stamp},
            audit_action=None)
        for org_type in org_types:
            database.execute("INSERT INTO opportunity_org_types VALUES (?,?)",
                             (opp_ids[rid], org_type))

    # RIVER's story: one application mid-preparation, one already awarded.
    preparing_id, _ = pipeline.shortlist(clients["RIVER"], opp_ids["D1"])
    application = pipeline.application_or_none(preparing_id)
    pipeline.advance(application, "preparing")
    for item in database.query(
            "SELECT * FROM checklist_items WHERE application_id=? AND"
            " kind='document' AND required=1", (preparing_id,)):
        pipeline.set_checklist_status(item["id"], "done",
                                      {"id": preparing_id})

    awarded_id, _ = pipeline.shortlist(clients["RIVER"], opp_ids["D8"])
    for item in database.query(
            "SELECT * FROM checklist_items WHERE application_id=? AND"
            " required=1 AND status='open'", (awarded_id,)):
        pipeline.set_checklist_status(item["id"], "done", {"id": awarded_id})
    application = pipeline.application_or_none(awarded_id)
    pipeline.advance(application, "preparing")
    application = pipeline.application_or_none(awarded_id)
    pipeline.advance(application, "submitted", {"submit_date": _d(-30)})
    database.update_row(
        "applications", awarded_id,
        {"award_amount": 45_000, "award_date": _d(-10)},
        application_id=awarded_id,
        summary="award recorded [seed]")
    application = pipeline.application_or_none(awarded_id)
    pipeline.advance(application, "awarded")
