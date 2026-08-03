"""Authentication: scrypt password hashing, login/logout, role decorators."""

import functools
import hashlib
import hmac
import secrets
import time

from flask import Blueprint, abort, flash, g, redirect, render_template, request, \
    session, url_for

from . import db as database
from . import spec

bp = Blueprint("auth", __name__)

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 15, 8, 1  # N = werkzeug's default
_SCRYPT_MAXMEM = 64 * 1024 * 1024  # headroom over the 128*r*N bytes N=2**15 needs

# Login throttling: after _LOCKOUT_THRESHOLD consecutive failures for a
# username, further attempts are refused for _LOCKOUT_SECONDS *before* any
# password check or audit write — bounding the unauthenticated write path.
# In-memory and per-process, sized for the single-process localhost app.
_LOCKOUT_THRESHOLD = 5
_LOCKOUT_SECONDS = 60
_failed_logins = {}  # username -> [consecutive failures, last failure (monotonic)]


def _lockout_remaining(username):
    entry = _failed_logins.get(username)
    if not entry or entry[0] < _LOCKOUT_THRESHOLD:
        return 0
    remaining = _LOCKOUT_SECONDS - (time.monotonic() - entry[1])
    if remaining <= 0:
        del _failed_logins[username]  # window expired; the slate is wiped
        return 0
    return remaining


def _record_failure(username):
    if username not in _failed_logins and len(_failed_logins) >= 1024:
        del _failed_logins[next(iter(_failed_logins))]  # bound memory growth
    entry = _failed_logins.setdefault(username, [0, 0.0])
    entry[0] += 1
    entry[1] = time.monotonic()


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R,
                            p=_SCRYPT_P, maxmem=_SCRYPT_MAXMEM)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password, stored):
    try:
        algo, n, r, p, salt_hex, digest_hex = stored.split("$")
        if algo != "scrypt":
            return False
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex),
                                n=int(n), r=int(r), p=int(p),
                                maxmem=_SCRYPT_MAXMEM)
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, AttributeError):
        return False


def require_roles(*roles):
    """Allow only the named roles (Admin implicitly allowed everywhere)."""
    allowed = set(roles) | {"admin"}

    def decorator(view):
        @functools.wraps(view)
        def wrapped(**kwargs):
            if g.user is None or g.user["role"] not in allowed:
                abort(403)
            return view(**kwargs)
        return wrapped
    return decorator


def internal_roles(view):
    return require_roles(*spec.INTERNAL_ROLES)(view)


@bp.route("/login", methods=("GET", "POST"))
def login():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()
        password = request.form.get("password") or ""
        remaining = _lockout_remaining(username)
        if remaining:
            flash("Too many failed attempts. Try again in"
                  f" {int(remaining) + 1} seconds.", "error")
            return render_template("login.html")
        row = database.one("SELECT * FROM users WHERE username=?", (username,))
        if row and row["active"] and verify_password(password, row["password_hash"]):
            _failed_logins.pop(username, None)
            session.clear()
            session["user_id"] = row["id"]
            g.user = row
            database.audit("login", "users", row["id"],
                           summary=f"{row['username']} logged in")
            return redirect(url_for("dashboard.index"))
        g.user = None
        _record_failure(username)
        database.audit("login_failed", "users",
                       row["id"] if row else None,
                       summary=f"failed login for '{username}'")
        flash("Invalid username or password.", "error")
    return render_template("login.html")


@bp.route("/logout", methods=("POST",))
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
