"""Admin-only: Users screen and Audit Log screen (paginated, CSV-exportable)."""

import csv

from flask import Blueprint, flash, g, redirect, render_template, request, \
    stream_with_context, url_for

from .. import csvout
from .. import db as database
from .. import spec, validation
from ..auth import hash_password, require_roles

bp = Blueprint("admin", __name__)

AUDIT_PAGE_ROWS = 500  # per audit-log page; the CSV export is uncapped

# One home for the audit-log row query: the page and the CSV export read the
# same shape. Callers append their own WHERE tail.
AUDIT_ROW_SQL = ("SELECT a.*, u.display_name actor_name FROM audit_log a LEFT"
                 " JOIN users u ON u.id=a.actor_id WHERE ")
AUDIT_CSV_HEADER = ["When", "Actor", "Action", "Entity", "Entity ID",
                    "Application ID", "Summary"]

# The free-text half of the user form, rendered through the shared spec_field
# macro. The role/client selects stay hand-written (their option labels come
# from spec.ROLES and the clients table, not spec.OPTION_LABELS), and the
# password box is hand-written precisely so it can never carry a value=.
USER_TEXT_FIELDS = [
    {"name": "username", "label": "Username", "type": "text", "required": True,
     "max_length": 60, "help": "No spaces; max 60 characters."},
    {"name": "display_name", "label": "Display Name", "type": "text",
     "required": True, "max_length": 120},
    {"name": "email", "label": "Email", "type": "text", "required": True,
     "max_length": 254},
]


class _Echo:
    """A write-only sink whose write() hands the text straight back, so
    csv.writer can format one row at a time with nothing accumulating."""

    def write(self, value):
        return value


def _validate_user_form(form, editing=None):
    errors = {}
    username = (form.get("username") or "").strip().lower()
    display_name = (form.get("display_name") or "").strip()
    email = (form.get("email") or "").strip()
    role = form.get("role", "")
    client_id = form.get("client_id") or None
    if client_id is not None:
        try:
            client_id = int(client_id)
        except ValueError:
            client_id = None
    password = form.get("password") or ""

    if not username or len(username) > 60 or " " in username:
        errors["username"] = spec.USERNAME_REQUIRED_MESSAGE
    else:
        clash = database.one("SELECT id FROM users WHERE username=?", (username,))
        if clash and (editing is None or clash["id"] != editing["id"]):
            errors["username"] = "Username is already in use."
    if not display_name or len(display_name) > 120:
        errors["display_name"] = spec.DISPLAY_NAME_REQUIRED_MESSAGE
    if not email or len(email) > 254 or not validation._EMAIL_RE.match(email):
        errors["email"] = spec.EMAIL_REQUIRED_MESSAGE
    if role not in spec.ROLE_KEYS:
        errors["role"] = "Role is invalid."
    if role in spec.CLIENT_ROLES:
        client = database.one("SELECT * FROM clients WHERE id=?",
                              (client_id,)) if client_id else None
        if client is None:
            errors["client_id"] = "Client users must be linked to a client."
    else:
        client_id = None
    if editing is None and len(password) < spec.PASSWORD_MIN_LENGTH:
        errors["password"] = spec.PASSWORD_MIN_MESSAGE
    if editing is not None and password and len(password) < spec.PASSWORD_MIN_LENGTH:
        errors["password"] = f"New password must be at least {spec.PASSWORD_MIN_LENGTH} characters."

    return ({"username": username, "display_name": display_name, "email": email,
             "role": role, "client_id": client_id},
            password, errors)


def _users_page(values=None, errors=None, edit_id=None, status=200):
    """The Users screen, optionally re-rendered around a rejected submission.

    `values` is the cleaned form dict from _validate_user_form, which by
    construction holds no password — the password is returned separately and
    is never handed to the template, so a rejected form cannot echo it back
    into the HTML. `edit_id` says the values belong to that row's edit form
    rather than to the New User form, so only one of the two is repopulated.
    """
    total = database.one("SELECT COUNT(*) n FROM users")["n"]
    rows = database.query(
        "SELECT u.*, c.client_name FROM users u LEFT JOIN clients c ON"
        " c.id=u.client_id ORDER BY u.username LIMIT ?", (spec.LIST_MAX_ROWS,))
    clients = database.query("SELECT * FROM clients ORDER BY client_name")
    return render_template("users.html", users=rows, users_total=total,
                           clients=clients, fields=USER_TEXT_FIELDS,
                           values=values or {}, errors=errors or {},
                           edit_id=edit_id), status


@bp.route("/users")
@require_roles()
def users():
    return _users_page()


@bp.route("/users/new", methods=("POST",))
@require_roles()
def new_user():
    values, password, errors = _validate_user_form(request.form)
    if errors:
        return _users_page(values=values, errors=errors, status=400)
    values["password_hash"] = hash_password(password)
    database.insert("users", values,
                    summary=f"user '{values['username']}'"
                            f" ({spec.ROLE_LABELS[values['role']]}) created")
    flash("User created.", "ok")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:user_id>/edit", methods=("POST",))
@require_roles()
def edit_user(user_id):
    row = database.one("SELECT * FROM users WHERE id=?", (user_id,))
    if row is None:
        flash("User not found.", "error")
        return redirect(url_for("admin.users"))
    values, password, errors = _validate_user_form(request.form, editing=row)
    active = 1 if request.form.get("active") == "on" else 0
    # The two account-safety rules are per-field errors like any other, so they
    # come back attached to the control that caused them instead of as a flash
    # on a screen that has thrown the edit away.
    if row["id"] == g.user["id"] and not active:
        errors["active"] = "You cannot deactivate your own account."
    elif row["role"] == "admin" and (values["role"] != "admin" or not active) \
            and database.one(
                "SELECT 1 FROM users WHERE role='admin' AND active=1 AND id!=?"
                " LIMIT 1", (row["id"],)) is None:
        errors["role"] = ("The last active admin cannot be deactivated or"
                          " moved to another role.")
    if errors:
        return _users_page(values={**values, "active": active}, errors=errors,
                           edit_id=user_id, status=400)
    if password:
        values["password_hash"] = hash_password(password)
    values["active"] = active
    database.update_row("users", user_id, values,
                        summary=f"user '{values['username']}' edited"
                                + ("" if values["active"] else " (deactivated)"))
    flash("User updated.", "ok")
    return redirect(url_for("admin.users"))


def _audit_csv(where, args):
    """Every (filtered) entry as one uncapped CSV — the whole append-only
    trail — streamed a row at a time so the table is never held in memory.

    The row set is frozen at `hi`, the highest id at request time, which is
    what keeps the export's own audit entry out of its own output: the old
    implementation got that for free by fetching every row before writing the
    entry, and the snapshot reproduces it exactly.

    stream_with_context re-enters the app context for the generator, so the
    connection it opens is a live one owned by that context and closed by the
    usual teardown when the last row has gone out.
    """
    snap = database.one(
        f"SELECT COUNT(*) n, MAX(a.id) hi FROM audit_log a WHERE {where}",  # noqa: S608
        args)
    database.audit("export", "audit_log", None,
                   summary=f"audit log exported as csv ({snap['n']} entries)")
    sql = f"{AUDIT_ROW_SQL}{where} AND a.id<=? ORDER BY a.id"
    row_args = (*args, snap["hi"] or 0)

    @stream_with_context
    def rows():
        writer = csv.writer(_Echo())
        yield writer.writerow(AUDIT_CSV_HEADER)
        for r in database.get_db().execute(sql, row_args):
            yield writer.writerow(csvout.csv_safe(
                [r["created_at"], r["actor_name"] or "system", r["action"],
                 r["entity_type"], r["entity_id"], r["application_id"],
                 r["summary"]]))

    # The helper takes the body as-is, so the generator stays lazy — unbuffered.
    return csvout.download(rows(), "audit-log")


@bp.route("/audit-log")
@require_roles()
def audit_log():
    action = request.args.get("action") or None
    entity = request.args.get("entity_type") or None
    actor = request.args.get("actor_id") or None
    where = "1=1"
    args = []
    if action:
        where += " AND a.action=?"
        args.append(action)
    if entity:
        where += " AND a.entity_type=?"
        args.append(entity)
    if actor:
        where += " AND a.actor_id=?"
        args.append(actor)
    if request.args.get("format") == "csv":
        return _audit_csv(where, args)
    page = max(request.args.get("page", type=int) or 1, 1)
    # Count over audit_log alone: every filter sits on `a`, and the LEFT JOIN
    # to users only decorates rows — it can neither add nor drop one.
    total = database.one(
        f"SELECT COUNT(*) n FROM audit_log a WHERE {where}",  # noqa: S608
        args)["n"]
    rows = database.query(
        f"{AUDIT_ROW_SQL}{where} ORDER BY a.id DESC LIMIT ? OFFSET ?",
        (*args, AUDIT_PAGE_ROWS, (page - 1) * AUDIT_PAGE_ROWS))
    actors = database.query("SELECT id, display_name FROM users ORDER BY"
                            " display_name")
    # Served by idx_audit_entity_type as a covering index scan (no table read,
    # no sort) — there is no static list of audited tables to build it from.
    entity_types = [r["entity_type"] for r in database.query(
        "SELECT DISTINCT entity_type FROM audit_log ORDER BY entity_type")]
    return render_template("audit_log.html", entries=rows, actors=actors,
                           entity_types=entity_types, page=page, total=total,
                           last=min(page * AUDIT_PAGE_ROWS, total),
                           action_filter=action, entity_filter=entity,
                           actor_filter=actor)
