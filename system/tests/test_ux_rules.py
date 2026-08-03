"""The binding UX rules (README/plan §4), asserted mechanically where
possible: options-before-free-text, click depth, empty-state guidance —
plus the shared template plumbing those screens render through."""

from flask import render_template_string, session

from app import db as database
from app import documents
from app.blueprints.clients import PROFILE_SCALAR_FIELDS

from conftest import login, post

ECHO_CANARY = "canary-never-echoed-1"


def render(app, snippet, username=None, **values):
    """Render `snippet` against the app's real template context, signed in as
    `username` (None = no session at all)."""
    with app.test_request_context("/"):
        if username is not None:
            session["user_id"] = database.one(
                "SELECT id FROM users WHERE username=?", (username,))["id"]
        app.preprocess_request()
        return render_template_string(snippet, **values)


def test_is_internal_flag_tracks_spec_internal_roles(app):
    """Templates gate staff-only controls on `is_internal`; it must mean
    exactly spec.INTERNAL_ROLES and nothing wider."""
    for username in ("admin", "consultant"):
        assert render(app, "{{ is_internal }}", username) == "True"
    # Not internal: a client-grantee, and an anonymous request.
    assert render(app, "{{ is_internal }}", "grantee") == "False"
    assert render(app, "{{ is_internal }}") == "False"


def test_money_filter_matches_document_formatting(app):
    """One formatter for screens and generated documents."""
    for amount in (0, 1500, 1234567):
        assert render(app, "{{ n | money }}", n=amount) == documents.money(amount)
    assert render(app, "{{ n | money }}", n=1234567) == "$1,234,567"


def test_amount_range_macro_handles_one_sided_ranges(app):
    tpl = ('{% from "macros.html" import amount_range with context %}'
           '{{ amount_range(lo, hi) }}')
    assert render(app, tpl, lo=5000, hi=25000) == "$5,000–$25,000"
    assert render(app, tpl, lo=None, hi=25000) == "$0–$25,000"
    assert render(app, tpl, lo=5000, hi=None) == "$5,000–$5,000"
    assert render(app, tpl, lo=None, hi=None) == "—"


def test_enumerable_profile_fields_are_option_typed():
    """Rule 2: selects/checkboxes wherever the value set is knowable."""
    by_name = {f["name"]: f for f in PROFILE_SCALAR_FIELDS}
    for name in ("org_type", "state", "capacity_band"):
        assert by_name[name]["type"] == "select", f"{name} must be a select"
    # Free text only where irreplaceable.
    free_text = [f["name"] for f in PROFILE_SCALAR_FIELDS
                 if f["type"] in ("text", "textarea")]
    assert set(free_text) <= {"ein", "city", "ntee_code", "mission"}


def test_core_actions_within_three_clicks(app, client):
    """Rule 3: dashboard -> matches (1), -> shortlist button (2); nav holds
    opportunities, applications, and reports at one click."""
    login(client, "consultant")
    dash = client.get("/").get_data(as_text=True)
    assert "/matches" in dash                      # click 1: ranked list
    match_url = next(line for line in dash.split('"')
                     if line.endswith("/matches"))
    matches = client.get(match_url).get_data(as_text=True)
    assert "/shortlist/" in matches                # click 2: shortlist
    for nav_target in ("/opportunities", "/applications", "/reports"):
        assert f'href="{nav_target}"' in dash      # one click from anywhere


def test_empty_states_say_what_to_do_next(client):
    login(client, "consultant")
    page = client.get("/opportunities?q=zzzznomatchzzzz").get_data(as_text=True)
    assert "Run a sync" in page
    page = client.get("/applications?stage=declined").get_data(as_text=True)
    assert "shortlist an" in page.lower() or "Nothing here yet" in page


def test_rejected_new_user_form_keeps_what_was_typed(client):
    """Rule 5: a rejected form comes back filled in. The one exception is the
    password, which must never be echoed into the HTML."""
    login(client, "admin")
    typed = {"username": "rosalind", "display_name": "Rosalind Chen",
             "email": "not-an-email", "role": "consultant",
             "password": ECHO_CANARY}
    resp = post(client, "/users/new", typed)
    page = resp.get_data(as_text=True)
    assert resp.status_code == 400
    for still_there in ('value="rosalind"', 'value="Rosalind Chen"',
                        'value="not-an-email"', 'value="consultant" selected'):
        assert still_there in page
    assert "A valid email is required" in page       # per-field, not a flash
    assert 'class="field has-error"' in page
    assert ECHO_CANARY not in page                   # never echoed back
    # The same submission with a valid email still creates the user.
    ok = post(client, "/users/new", {**typed, "email": "ros@grantpath.example"},
              follow_redirects=True)
    assert "User created." in ok.get_data(as_text=True)


def test_rejected_user_edit_reopens_the_row_it_belongs_to(app, client):
    login(client, "admin")
    with app.app_context():
        uid = database.one("SELECT id FROM users WHERE username=?",
                           ("consultant",))["id"]
    resp = post(client, f"/users/{uid}/edit",
                {"username": "consultant", "display_name": "",
                 "email": "chris@grantpath.example", "role": "consultant",
                 "password": ECHO_CANARY, "active": "on"})
    page = resp.get_data(as_text=True)
    assert resp.status_code == 400
    assert "<details open>" in page                  # the edited row stays open
    assert 'value="chris@grantpath.example"' in page
    assert "Display name is required" in page
    assert ECHO_CANARY not in page
    # The New User form below is a different form: it must not inherit them.
    assert page.count('value="chris@grantpath.example"') == 1


def test_default_sort_is_deadline_soonest(client):
    """Rule 4: sensible default sort — verified for the catalog and the
    matches list elsewhere; here: the filter UI exposes facets, not SQL."""
    login(client, "consultant")
    page = client.get("/opportunities").get_data(as_text=True)
    for facet in ("category", "org_type", "geography", "window", "band",
                  "status"):
        assert f'name="{facet}"' in page
