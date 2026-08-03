"""The README documents the demo credentials the seed actually creates —
asserted mechanically so the table cannot drift from seed.DEMO_USERS."""

from pathlib import Path

from app import seed

README = Path(__file__).resolve().parents[2] / "README.md"


def credential_rows():
    """(username, password, role) per row of the README credentials table."""
    rows, in_table = [], False
    for line in README.read_text().splitlines():
        if line.startswith("## Demo credentials"):
            in_table = True
            continue
        if not in_table:
            continue
        if not line.startswith("|"):
            if rows:
                break
            continue
        cells = [c.strip().strip("`") for c in line.strip("|").split("|")]
        if cells[0].lower() == "username" or set(cells[0]) <= {"-", ":"}:
            continue           # header and separator rows
        rows.append(tuple(cells[:3]))
    return rows


def test_readme_lists_every_demo_user():
    documented = [r[0] for r in credential_rows()]
    assert documented == [u[0] for u in seed.DEMO_USERS]


def test_readme_passwords_match_the_seed():
    documented = {r[0]: r[1] for r in credential_rows()}
    for username, password, *_ in seed.DEMO_USERS:
        assert documented[username] == password, f"{username} password drifted"


def test_readme_roles_match_the_seed():
    """The role cell carries prose ("Consultant (whole portfolio)"), so match
    on the seeded role token with underscores written as hyphens."""
    documented = {r[0]: r[2].lower() for r in credential_rows()}
    for username, _password, _display, _email, role, _code in seed.DEMO_USERS:
        assert role.replace("_", "-") in documented[username], (
            f"{username} role drifted from {role}")
