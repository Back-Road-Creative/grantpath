"""Dashboard: the consultant's working view — pipeline funnel, deadlines,
awards YTD + win rate, per-client fresh matches, overdue checklist items.
Client-Grantee users see the same view scoped to their own organization."""

from flask import Blueprint, render_template

from .. import db as database
from .. import matching, scope, spec

bp = Blueprint("dashboard", __name__)

# A catalog older than this is announced here. Sources already prints each
# last_sync_at, but only to someone who went looking; this reaches the
# consultant who did not, next to the numbers the stale catalog produced.
SYNC_STALE_DAYS = 7


@bp.route("/")
def index():
    client_where, params = scope.visible_clients_clause()
    today = database.today()
    horizon = database.query("SELECT date(?, '+30 days')", (today,))[0][0]

    funnel = {k: 0 for k in spec.APP_STAGE_KEYS if k != "discovered"}
    for row in database.query(
            "SELECT a.stage, COUNT(*) n FROM applications a JOIN clients c ON"
            f" c.id=a.client_id WHERE {client_where} GROUP BY a.stage", params):
        funnel[row["stage"]] = row["n"]

    year_start = today[:4] + "-01-01"
    awards = database.one(
        "SELECT COUNT(*) n, COALESCE(SUM(a.award_amount), 0) total"
        " FROM applications a JOIN clients c ON c.id=a.client_id"
        f" WHERE {client_where} AND a.award_date IS NOT NULL"
        " AND a.award_date >= ?", (*params, year_start))
    # Win rate is all-time: awarded / (awarded + declined), closed included
    # (an award or a decline survives the move to closed).
    outcomes = database.one(
        "SELECT SUM(a.award_date IS NOT NULL) won,"
        " SUM(a.declined_date IS NOT NULL) lost"
        " FROM applications a JOIN clients c ON c.id=a.client_id"
        f" WHERE {client_where}", params)
    decided = (outcomes["won"] or 0) + (outcomes["lost"] or 0)
    win_rate = (round(100 * (outcomes["won"] or 0) / decided)
                if decided else None)

    deadlines = database.query(
        "SELECT a.id app_id, o.title, o.close_date, c.client_code"
        " FROM applications a JOIN opportunities o ON o.id=a.opportunity_id"
        f" JOIN clients c ON c.id=a.client_id WHERE {client_where}"
        " AND a.stage IN ('shortlisted', 'preparing') AND o.close_date >= ?"
        " AND o.close_date <= ? ORDER BY o.close_date LIMIT ?",
        (*params, today, horizon, spec.DASHBOARD_MAX_ROWS))

    overdue = database.query(
        "SELECT i.*, a.id app_id, o.title opp_title, c.client_code"
        " FROM checklist_items i JOIN applications a ON a.id=i.application_id"
        " JOIN opportunities o ON o.id=a.opportunity_id"
        f" JOIN clients c ON c.id=a.client_id WHERE {client_where}"
        " AND i.status='open' AND i.due_date IS NOT NULL AND i.due_date < ?"
        " AND a.stage IN ('shortlisted', 'preparing', 'submitted')"
        " ORDER BY i.due_date LIMIT ?",
        (*params, today, spec.DASHBOARD_MAX_ROWS))

    last_sync = database.one(
        "SELECT MAX(last_sync_at) stamp FROM sources")["stamp"]
    # db.now()'s format sorts lexically, so the cutoff is a plain string <
    # (catalog.reap_stale_runs uses the same trick). Never synced is stale.
    cutoff = database.query("SELECT strftime('%Y-%m-%dT%H:%M:%SZ','now',?)",
                            (f"-{SYNC_STALE_DAYS} days",))[0][0]
    sync_stale = last_sync is None or last_sync < cutoff
    fresh = []
    clients = database.query(
        f"SELECT c.* FROM clients c WHERE {client_where}"
        " ORDER BY c.client_name LIMIT 25", params)
    if clients:
        # One catalog read and one applications read for the whole table —
        # not one of each per client.
        ids = [row["id"] for row in clients]
        ranked_by_client = matching.matches_for_clients(
            ids, min_score=spec.MATCH_HIGHLIGHT_SCORE)
        marks = ",".join("?" * len(ids))
        shortlisted = {}
        for row in database.query(
                "SELECT client_id, opportunity_id FROM applications"
                f" WHERE client_id IN ({marks})", ids):
            shortlisted.setdefault(row["client_id"], set()).add(
                row["opportunity_id"])
        for row in clients:
            taken = shortlisted.get(row["id"], set())
            fresh.append(
                {"client": row,
                 "count": sum(1 for m in ranked_by_client.get(row["id"], [])
                              if m["opp"]["id"] not in taken)})

    return render_template(
        "dashboard.html", funnel=funnel, awards=awards, win_rate=win_rate,
        deadlines=deadlines, overdue=overdue, fresh=fresh,
        last_sync=last_sync, highlight=spec.MATCH_HIGHLIGHT_SCORE,
        sync_stale=sync_stale, stale_days=SYNC_STALE_DAYS)
