"""GrantPath application factory."""

import hmac
import secrets
import sqlite3
from pathlib import Path

import click
from flask import Flask, abort, flash, g, redirect, request, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from . import db as database
from . import documents, spec, validation

# Endpoints reachable without a session.
PUBLIC_ENDPOINTS = {"auth.login", "static"}


def create_app(instance_path=None, database_path=None):
    app = Flask(
        __name__,
        instance_path=str(instance_path) if instance_path else None,
        instance_relative_config=True,
        template_folder="../templates",
        static_folder="../static",
    )
    # Everything under instance/ (database, session secret) is owner-only:
    # 0700 directories, 0600 files.
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    Path(app.instance_path).chmod(0o700)

    secret_file = Path(app.instance_path) / "secret_key"
    if not secret_file.exists():
        secret_file.write_text(secrets.token_hex(32))
    secret_file.chmod(0o600)
    app.config["SECRET_KEY"] = secret_file.read_text().strip()
    app.config["DATABASE"] = str(
        database_path or Path(app.instance_path) / "grantpath.sqlite3"
    )
    db_file = Path(app.config["DATABASE"])
    db_file.touch()
    db_file.chmod(0o600)  # WAL/-shm sidecars inherit the database file's mode
    app.config["MAX_CONTENT_LENGTH"] = spec.MAX_UPLOAD_BYTES
    # HttpOnly is Flask's default. SESSION_COOKIE_SECURE stays unset on purpose:
    # the app ships plain-HTTP on localhost; enable it behind TLS.
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    app.teardown_appcontext(database.close_db)

    from . import auth
    from .blueprints import admin, applications, clients, dashboard, \
        documents_ui, opportunities, reports, sync

    app.register_blueprint(auth.bp)
    app.register_blueprint(dashboard.bp)
    app.register_blueprint(clients.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(applications.bp)
    app.register_blueprint(documents_ui.bp)
    app.register_blueprint(opportunities.bp)
    app.register_blueprint(reports.bp)
    app.register_blueprint(sync.bp)
    sync.register_cli(app)
    from . import assist
    assist.register_cli(app)

    @app.before_request
    def gate():
        g.user = None
        # Static assets need nothing below, so they return before the user
        # SELECT and never open a database connection. Neither check under
        # here weakens: "static" is already in PUBLIC_ENDPOINTS so it never
        # required a session, and the endpoint resolves only for the methods
        # the static rule allows — a POST to /static/… fails routing and
        # arrives with endpoint None, still reaching the CSRF check. The rest
        # of PUBLIC_ENDPOINTS (auth.login) stays on the slow path: its POST is
        # the one public state-changing request and must be CSRF-checked.
        if request.endpoint == "static":
            return None
        user_id = session.get("user_id")
        if user_id is not None:
            row = database.one("SELECT * FROM users WHERE id=? AND active=1", (user_id,))
            if row is None:
                session.clear()
            else:
                g.user = row
        if request.endpoint in PUBLIC_ENDPOINTS or request.endpoint is None:
            pass
        elif g.user is None:
            return redirect(url_for("auth.login"))
        # CSRF: every state-changing request must carry the session token.
        if request.method == "POST":
            token = session.get("csrf_token")
            sent = request.form.get("csrf_token")
            if not token or not sent or not hmac.compare_digest(sent, token):
                abort(400, description="Invalid or missing CSRF token.")
        return None

    @app.errorhandler(RequestEntityTooLarge)
    def upload_too_large(error):
        flash(f"Upload exceeds the {spec.MAX_UPLOAD_BYTES // (1024 * 1024)} MB"
              " limit.", "error")
        # Never request.referrer: Referer is set by whoever wrote the form, so
        # a page on another site that POSTs an oversized body here would bounce
        # the operator straight back to that site — an open redirect out of the
        # app. The target is computed from our own routing table instead, so no
        # part of the request can steer it.
        return redirect(url_for("dashboard.index"))

    app.jinja_env.filters["money"] = documents.money

    @app.context_processor
    def inject():
        user = g.get("user")
        return {
            "spec": spec,
            "current_user": user,
            # Single source of truth for "staff, not a client-grantee" in
            # templates — mirrors auth.internal_only's spec.INTERNAL_ROLES.
            "is_internal": user is not None
            and user["role"] in spec.INTERNAL_ROLES,
            "csrf_token": _csrf_token,
            "role_label": lambda k: spec.ROLE_LABELS.get(k, k),
            "option_label": lambda k: spec.OPTION_LABELS.get(k, k),
        }

    @app.cli.command("init-db")
    def init_db_command():
        database.init_db()
        print("Database initialized.")

    @app.cli.command("seed")
    def seed_command():
        from . import seed
        seed.run()
        print("Seed data loaded.")

    @app.cli.command("create-user")
    @click.option("--username", prompt=True)
    @click.option("--display-name", prompt="Display name")
    @click.option("--email", prompt=True)
    @click.option("--role", default="admin", show_default=True,
                  type=click.Choice(spec.ROLE_KEYS))
    @click.option("--client-code", default=None,
                  help="Required for client roles, refused for internal ones.")
    def create_user_command(username, display_name, email, role, client_code):
        """Create an account — the first admin of a real (unseeded) install.

        The password is prompted for, never an argument: argv is visible in
        shell history and in the process table.
        """
        from . import auth
        username, display_name = username.strip().lower(), display_name.strip()
        email = email.strip()
        if not username or " " in username or len(username) > 60:
            raise click.ClickException(spec.USERNAME_REQUIRED_MESSAGE)
        if database.one("SELECT id FROM users WHERE username=?", (username,)):
            raise click.ClickException(f"Username '{username}' is already in use.")
        if not display_name or len(display_name) > 120:
            raise click.ClickException(spec.DISPLAY_NAME_REQUIRED_MESSAGE)
        if not validation._EMAIL_RE.match(email) or len(email) > 254:
            raise click.ClickException(spec.EMAIL_REQUIRED_MESSAGE)
        # The users table binds role to client_id structurally; fail here with
        # a sentence rather than letting sqlite raise a CHECK violation.
        client_id = None
        if role in spec.CLIENT_ROLES:
            row = database.one("SELECT id FROM clients WHERE client_code=?",
                               (client_code,)) if client_code else None
            if row is None:
                raise click.ClickException(
                    f"Role '{role}' is a client role: pass --client-code with an"
                    " existing client's code.")
            client_id = row["id"]
        elif client_code:
            raise click.ClickException(
                f"Role '{role}' is internal and cannot be linked to a client;"
                " drop --client-code.")
        password = _prompt_password()
        database.insert(
            "users",
            {"username": username, "password_hash": auth.hash_password(password),
             "display_name": display_name, "email": email, "role": role,
             "client_id": client_id},
            summary=f"user '{username}' ({spec.ROLE_LABELS[role]}) created"
                    " via CLI")
        click.echo(f"User '{username}' created ({spec.ROLE_LABELS[role]}).")

    @app.cli.command("reset-password")
    @click.argument("username")
    def reset_password_command(username):
        """Set a new password for USERNAME (prompted, never in argv)."""
        from . import auth
        username = username.strip().lower()
        row = database.one("SELECT id FROM users WHERE username=?", (username,))
        if row is None:
            raise click.ClickException(f"No user named '{username}'.")
        password = _prompt_password()
        # audit_action=None: update_row's automatic diff would copy the stored
        # hash into the audit summary. One explicit entry instead.
        database.update_row("users", row["id"],
                            {"password_hash": auth.hash_password(password)},
                            audit_action=None)
        database.audit("update", "users", row["id"],
                       summary=f"password reset for '{username}' via CLI")
        click.echo(f"Password reset for '{username}'.")

    @app.cli.command("reseed-demo")
    def reseed_demo_command():
        """Re-date the demo pack in place — nothing is dropped or recreated."""
        from . import seed
        try:
            updated, missing = seed.reseed_demo()
        except LookupError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Re-dated {updated} demo opportunities."
                   + (f" {missing} are no longer present and were left alone."
                      if missing else ""))

    @app.cli.command("backup")
    @click.option("--out", default=None, type=click.Path(dir_okay=False, path_type=Path),
                  help="Write here instead of instance/backups/ — a backup on"
                       " the same disk as the database is not yet off-site.")
    def backup_command(out):
        """Write a timestamped copy of the database — safe while the app runs."""
        try:
            path = database.backup(out)
        except FileExistsError as exc:
            raise click.ClickException(
                f"{exc} already exists; refusing to overwrite it.") from exc
        except sqlite3.OperationalError as exc:
            # A bad --out (missing or unwritable directory) surfaces here as
            # sqlite's "unable to open database file"; keep it a clean message
            # rather than a raw traceback. db.backup already removed any partial.
            raise click.ClickException(
                f"could not write the backup to {out}: {exc}."
                " Check the destination directory exists and is writable.") from exc
        click.echo(f"Backup written to {path} ({path.stat().st_size} bytes).")

    return app


def _prompt_password():
    """Read a password from the terminal (or stdin), held to the same minimum
    the admin user form enforces."""
    password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    if len(password) < spec.PASSWORD_MIN_LENGTH:
        raise click.ClickException(spec.PASSWORD_MIN_MESSAGE)
    return password


def _csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(16)
    return session["csrf_token"]
