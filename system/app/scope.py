"""Client-scoping loaders and visibility filters.

Client-Grantee users resolve every record through their own client; anything
else 404s (existence is not disclosed). Internal roles see the whole portfolio.
"""

from flask import abort, g

from . import db as database
from . import pipeline, spec


def is_client_user():
    # g.get: outside a request (CLI commands) no user is set — internal view.
    user = g.get("user")
    return user is not None and user["role"] in spec.CLIENT_ROLES


def client_or_404(client_id):
    row = database.one("SELECT * FROM clients WHERE id=?", (client_id,))
    if row is None or (is_client_user() and g.user["client_id"] != row["id"]):
        abort(404)
    return row


def application_or_404(app_id):
    """An application the current user may reach, or 404.

    The application-level twin of client_or_404: a Client-Grantee reaching for
    another organization's application gets the same answer as for one that
    does not exist. One home for the rule, so the applications and documents
    screens cannot drift apart on it.
    """
    row = pipeline.application_or_none(app_id)
    if row is None or (is_client_user()
                       and g.user["client_id"] != row["client_id_"]):
        abort(404)
    return row


def visible_clients_clause():
    """(where_sql, params) limiting clients to what the current user may see.

    For use in queries with a clients table aliased c.
    """
    if is_client_user():
        return "c.id = ?", (g.user["client_id"],)
    return "1=1", ()
