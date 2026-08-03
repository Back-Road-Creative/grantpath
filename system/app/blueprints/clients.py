"""Clients (grantee organizations): list, registration, detail.

Genesis keeps the client record minimal — name, code, contact. The full
import-first grantee profile (EIN prefill, focus areas, geographies,
certifications) arrives with the matching phase.
"""

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from .. import db as database
from .. import matching, profiles, propublica, scope, spec, validation
from ..auth import require_roles

bp = Blueprint("clients", __name__)

# Grantee profile: options-first fields (selects/checkboxes); free text only
# where irreplaceable (mission).
PROFILE_SCALAR_FIELDS = [
    {"name": "ein", "label": "EIN", "type": "text", "required": False,
     "max_length": 12, "help": "9 digits; use Prefill from EIN when online."},
    {"name": "org_type", "label": "Organization Type", "type": "select",
     "required": False, "options": [k for k, _ in spec.ORG_TYPES]},
    {"name": "city", "label": "City", "type": "text", "required": False,
     "max_length": 80},
    {"name": "state", "label": "Home State", "type": "select",
     "required": False, "options": spec.US_STATES},
    {"name": "capacity_band", "label": "Capacity (award size the org can"
     " manage)", "type": "select", "required": False,
     "options": spec.CAPACITY_BANDS},
    {"name": "annual_revenue", "label": "Annual Revenue (USD)",
     "type": "number", "required": False, "min": 0},
    {"name": "ntee_code", "label": "NTEE Code", "type": "text",
     "required": False, "max_length": 10},
    {"name": "mission", "label": "Mission Statement", "type": "textarea",
     "required": False, "max_length": 4000},
]

CLIENT_FIELDS = [
    {"name": "client_name", "label": "Organization Name", "type": "text",
     "required": True, "max_length": 120},
    {"name": "client_code", "label": "Client Code", "type": "text",
     "required": True, "pattern": r"^[A-Z]{3,6}$",
     "help": "3-6 uppercase letters; keys the client's records."},
    {"name": "primary_contact_name", "label": "Primary Contact Name",
     "type": "text", "required": True, "max_length": 120},
    {"name": "primary_contact_email", "label": "Primary Contact Email",
     "type": "email", "required": True, "max_length": 254},
    {"name": "phone", "label": "Phone", "type": "text", "required": False,
     "max_length": 40},
    {"name": "address", "label": "Address", "type": "textarea",
     "required": False, "max_length": 500},
    {"name": "notes", "label": "Notes", "type": "textarea",
     "required": False, "max_length": 4000},
]


@bp.route("/clients")
def list_clients():
    if scope.is_client_user():
        rows = database.query("SELECT * FROM clients WHERE id=?",
                              (g.user["client_id"],))
        total = len(rows)
    else:
        total = database.one("SELECT COUNT(*) n FROM clients")["n"]
        rows = database.query("SELECT * FROM clients ORDER BY client_name"
                              " LIMIT ?", (spec.LIST_MAX_ROWS,))
    return render_template("clients.html", clients=rows, clients_total=total)


@bp.route("/clients/new", methods=("GET", "POST"))
@require_roles("consultant")
def new_client():
    values, errors = {}, {}
    if request.method == "POST":
        values, errors = validation.validate_fields(CLIENT_FIELDS, request.form)
        if not errors and database.one(
                "SELECT 1 FROM clients WHERE client_code=?", (values["client_code"],)):
            errors["client_code"] = "Client Code is already in use."
        if not errors:
            client_id = database.insert(
                "clients", values,
                summary=f"Client {values['client_code']} ({values['client_name']})"
                        " registered")
            flash("Client registered.", "ok")
            return redirect(url_for("clients.client_detail", client_id=client_id))
    return render_template("form_page.html",
                           form_spec={"fields": CLIENT_FIELDS}, values=values,
                           errors=errors, action=url_for("clients.new_client"),
                           title="New Client", dynamic={})


@bp.route("/clients/<int:client_id>")
def client_detail(client_id):
    profile = profiles.load(client_id, scope.client_or_404(client_id))
    done, total, missing = profiles.completeness(profile)
    portal_users = database.query(
        "SELECT * FROM users WHERE client_id=? ORDER BY username", (client_id,))
    return render_template("client_detail.html", client=profile,
                           portal_users=portal_users, done=done, total=total,
                           missing=missing)


@bp.route("/clients/<int:client_id>/profile", methods=("GET", "POST"))
@require_roles("consultant")
def edit_profile(client_id, prefill=None):
    profile = profiles.load(client_id, scope.client_or_404(client_id))
    values = {f["name"]: profile[f["name"]] for f in PROFILE_SCALAR_FIELDS}
    picked = {"focus_areas": profile["focus_areas"],
              "geographies": profile["geographies"],
              "certifications": profile["certifications"]}
    errors = {}
    if prefill:
        values.update({k: v for k, v in prefill.items()
                       if k in values and v is not None})
        if prefill.get("focus_area") and \
                prefill["focus_area"] not in picked["focus_areas"]:
            picked["focus_areas"] = picked["focus_areas"] + [prefill["focus_area"]]
        if prefill.get("state") and prefill["state"] not in picked["geographies"]:
            picked["geographies"] = picked["geographies"] + [prefill["state"]]
    elif request.method == "POST":
        values, errors = validation.validate_fields(
            PROFILE_SCALAR_FIELDS,
            {k: v for k, v in request.form.items()
             if k not in ("focus_areas", "geographies", "certifications")})
        picked = {
            "focus_areas": [v for v in request.form.getlist("focus_areas")
                            if v in spec.FOCUS_AREA_KEYS],
            "geographies": [v for v in request.form.getlist("geographies")
                            if v in spec.GEOGRAPHIES],
            "certifications": [v for v in request.form.getlist("certifications")
                               if v in spec.CERTIFICATION_KEYS],
        }
        if values.get("ein") and propublica.normalize_ein(values["ein"]) is None:
            errors["ein"] = "EIN must be 9 digits."
        if not errors:
            values["ein"] = propublica.normalize_ein(values.get("ein"))
            with database.transaction():
                database.update_row(
                    "clients", client_id, values, old=profile,
                    summary=f"Client {profile['client_code']}: profile updated")
                profiles.save_options(client_id, "client_focus_areas",
                                      "focus_area", picked["focus_areas"])
                profiles.save_options(client_id, "client_geographies",
                                      "geography", picked["geographies"])
                profiles.save_options(client_id, "client_certifications",
                                      "certification",
                                      picked["certifications"])
            flash("Profile saved.", "ok")
            return redirect(url_for("clients.client_detail",
                                    client_id=client_id))
    return render_template("profile_form.html", client=profile, values=values,
                           picked=picked, errors=errors,
                           fields=PROFILE_SCALAR_FIELDS)


@bp.route("/clients/<int:client_id>/matches")
def client_matches(client_id):
    """'Available for you' — the sit-down opener: every open opportunity,
    fit-ranked with explainable reasons."""
    scope.client_or_404(client_id)
    try:
        min_score = max(int(request.args.get("min_score") or 0), 0)
    except ValueError:
        min_score = 0
    profile, ranked = matching.matches_for_client(client_id, min_score)
    done, total, missing = profiles.completeness(profile)
    return render_template("matches.html", client=profile, matches=ranked,
                           min_score=min_score, done=done, total=total,
                           missing=missing)


@bp.route("/clients/<int:client_id>/ein-prefill", methods=("POST",))
@require_roles("consultant")
def ein_prefill(client_id):
    """Explicit online action: EIN -> ProPublica -> pre-filled profile form.

    Nothing is saved until the operator reviews and submits the form. If the
    lookup fails (offline sit-down), fall back to manual entry."""
    scope.client_or_404(client_id)
    ein = propublica.normalize_ein(request.form.get("ein"))
    if ein is None:
        flash("EIN must be 9 digits.", "error")
        return redirect(url_for("clients.edit_profile", client_id=client_id))
    try:
        prefill = propublica.lookup(ein)
    except propublica.LookupError_ as exc:
        flash(f"EIN lookup unavailable ({exc}) — fill the profile manually and"
              " try the prefill again when online.", "error")
        return redirect(url_for("clients.edit_profile", client_id=client_id))
    prefill["ein"] = ein
    flash("Prefilled from the EIN registry — review and save.", "ok")
    return edit_profile(client_id=client_id, prefill=prefill)


@bp.route("/clients/<int:client_id>/ein-refresh", methods=("POST",))
@require_roles("consultant")
def ein_refresh(client_id):
    """Diff the stored profile against a fresh registry lookup — never write.

    Form 990 data moves upstream long after registration. One lookup, then a
    side-by-side of stored vs registry with a tick box per field: nothing is
    saved until the operator confirms, so a hand-entered value can never be
    silently overwritten."""
    profile = profiles.load(client_id, scope.client_or_404(client_id))
    ein = propublica.normalize_ein(profile["ein"])
    if ein is None:
        flash("Save a 9-digit EIN on the profile before refreshing from the"
              " registry.", "error")
        return redirect(url_for("clients.edit_profile", client_id=client_id))
    try:
        fresh = propublica.lookup(ein)
    except propublica.LookupError_ as exc:
        flash(f"EIN lookup unavailable ({exc}) — the stored profile is"
              " unchanged. Try again when online.", "error")
        return redirect(url_for("clients.client_detail", client_id=client_id))
    drift = propublica.diff_profile(profile, fresh)
    options = profiles.option_drift(profile, fresh)
    if not drift and not options:
        flash("Profile already matches the EIN registry — nothing to update.",
              "ok")
        return redirect(url_for("clients.client_detail", client_id=client_id))
    return render_template("profile_refresh.html", client=profile,
                           drift=_drift_view(drift) + _option_rows(options))


def _drift_view(drift):
    """Render rows for the confirm screen. A field the operator has filled in
    starts unticked: replacing it must be a deliberate click."""
    labels = {f["name"]: f["label"] for f in PROFILE_SCALAR_FIELDS}
    return [{"name": name, "label": labels[name], "stored": stored,
             "upstream": upstream, "checked": not stored}
            for name, stored, upstream in drift]


def _option_rows(options):
    """Confirm-screen rows for upstream option ADDITIONS, in the same shape as
    the scalar drift rows so the existing template renders them unchanged. The
    stored side is empty — an option refresh only ever adds to a list — and the
    default tick comes from profiles.option_drift (fill an empty list by
    default; adding to a curated one is a deliberate click)."""
    labels = {o["key"]: o["label"] for o in profiles.OPTION_SOURCES}
    return [{"name": f"opt:{key}:{value}", "label": labels[key],
             "stored": None, "upstream": value, "checked": checked}
            for key, value, checked in options]


@bp.route("/clients/<int:client_id>/ein-refresh/apply", methods=("POST",))
@require_roles("consultant")
def apply_ein_refresh(client_id):
    """Write only the fields and options the operator ticked, validated and
    audited. Scalar fields overwrite a column; options only ever add to a
    join-table — neither happens without a tick."""
    client = scope.client_or_404(client_id)
    profile = profiles.load(client_id, client)
    ticked = request.form.getlist("apply")
    chosen = [n for n in ticked if n in propublica.REFRESHABLE_FIELDS]
    fields = [f for f in PROFILE_SCALAR_FIELDS if f["name"] in chosen]
    values, errors = validation.validate_fields(
        fields, {n: request.form.get(f"new_{n}", "") for n in chosen})
    adds = profiles.parse_option_adds(ticked)
    if errors or (not fields and not adds):
        flash("Registry values failed validation; nothing was applied."
              if errors else
              "Nothing was applied — nothing was selected.", "error")
        return redirect(url_for("clients.client_detail", client_id=client_id))
    with database.transaction():
        if fields:
            database.update_row(
                "clients", client_id, values, old=client,
                summary=f"Client {profile['client_code']}: EIN registry refresh"
                        " applied")
        added = profiles.apply_option_adds(client_id, profile, adds)
        if added:
            database.audit(
                "update", "clients", entity_id=client_id,
                summary=f"Client {profile['client_code']}: EIN registry refresh"
                        f" added {added} option(s)")
    flash(f"Applied {len(values)} field(s) and {added} option(s) from the EIN"
          " registry.", "ok")
    return redirect(url_for("clients.client_detail", client_id=client_id))


@bp.cli.command("refresh-profiles")
def refresh_profiles_command():
    """Scan every client with an EIN for drift against the registry.

    Read-only by design: it reports what moved upstream and leaves the choice
    to the operator, who applies it per client from the client screen. It is
    a CLI command, not a button, because it makes one paced network call per
    client — that loop has no business inside a request."""
    rows = database.query("SELECT * FROM clients WHERE ein IS NOT NULL"
                          " AND ein != '' ORDER BY client_code")
    scanned = drifted = failed = 0
    for row, drift, error in propublica.scan_clients(rows):
        scanned += 1
        if error:
            failed += 1
            print(f"{row['client_code']}: lookup failed — {error}")
        elif drift:
            drifted += 1
            print(f"{row['client_code']}: " + "; ".join(
                f"{name} {old if old is not None else '(empty)'} -> {new}"
                for name, old, new in drift))
        else:
            print(f"{row['client_code']}: up to date")
    print(f"Scanned {scanned} client(s) with an EIN: {drifted} drifted,"
          f" {failed} lookup failure(s). No profile was changed — open a"
          " drifted client and use 'Refresh from EIN registry' to review"
          " and apply.")
    database.audit("sync", "clients",
                   summary=f"EIN registry scan: {scanned} scanned,"
                           f" {drifted} drifted, {failed} failed")


@bp.route("/clients/<int:client_id>/edit", methods=("GET", "POST"))
@require_roles("consultant")
def edit_client(client_id):
    client = scope.client_or_404(client_id)
    # Client Code keys the client's records — immutable after registration.
    fields = [f for f in CLIENT_FIELDS if f["name"] != "client_code"]
    values = {f["name"]: client[f["name"]] for f in fields}
    errors = {}
    if request.method == "POST":
        values, errors = validation.validate_fields(fields, request.form)
        if not errors:
            database.update_row(
                "clients", client_id, values, old=client,
                summary=f"Client {client['client_code']}: profile fields edited")
            flash("Client updated.", "ok")
            return redirect(url_for("clients.client_detail", client_id=client_id))
    return render_template(
        "form_page.html", form_spec={"fields": fields}, values=values,
        errors=errors, action=url_for("clients.edit_client", client_id=client_id),
        title=f"Edit Client — {client['client_code']}",
        note="Client Code is immutable: it keys the client's records.",
        dynamic={})
