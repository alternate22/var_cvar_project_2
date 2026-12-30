from functools import wraps
import hashlib
import os
from datetime import datetime, timedelta, timezone

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db_access import get_db_cursor

bp = Blueprint("auth", __name__)
_MAX_ATTEMPTS = int(os.getenv("LOGIN_MAX_ATTEMPTS", "6"))
_WINDOW_SECONDS = int(os.getenv("LOGIN_WINDOW_SECONDS", "300"))
_LOCK_SECONDS = int(os.getenv("LOGIN_LOCK_SECONDS", "600"))


def _client_ip() -> str:
    return request.remote_addr or "unknown"


def _is_locked(key: str) -> int:
    now = datetime.now(timezone.utc)
    with get_db_cursor() as (_, cur):
        cur.execute("SELECT locked_until, window_started_at FROM login_attempts WHERE attempt_key = %s", (key,))
        state = cur.fetchone()
    if not state:
        return 0
    locked_until = state["locked_until"]
    if locked_until and locked_until > now:
        return max(1, int((locked_until - now).total_seconds()))
    if not state["window_started_at"] or (now - state["window_started_at"]).total_seconds() > _WINDOW_SECONDS:
        with get_db_cursor(commit=True) as (_, cur):
            cur.execute("DELETE FROM login_attempts WHERE attempt_key = %s", (key,))
    return 0


def _record_failed(key: str) -> None:
    now = datetime.now(timezone.utc)
    with get_db_cursor(commit=True) as (_, cur):
        cur.execute(
            """
            INSERT INTO login_attempts(attempt_key, failed_count, window_started_at, locked_until)
            VALUES (%s, 1, %s, NULL)
            ON CONFLICT (attempt_key) DO UPDATE SET
                failed_count = CASE
                    WHEN login_attempts.window_started_at < %s THEN 1
                    ELSE login_attempts.failed_count + 1 END,
                window_started_at = CASE
                    WHEN login_attempts.window_started_at < %s THEN %s
                    ELSE login_attempts.window_started_at END,
                locked_until = CASE
                    WHEN (CASE WHEN login_attempts.window_started_at < %s THEN 1
                               ELSE login_attempts.failed_count + 1 END) >= %s
                    THEN %s ELSE NULL END
            """,
            (key, now, now - timedelta(seconds=_WINDOW_SECONDS), now - timedelta(seconds=_WINDOW_SECONDS), now,
             now - timedelta(seconds=_WINDOW_SECONDS), _MAX_ATTEMPTS, now + timedelta(seconds=_LOCK_SECONDS)),
        )


def _clear_failed(key: str) -> None:
    with get_db_cursor(commit=True) as (_, cur):
        cur.execute("DELETE FROM login_attempts WHERE attempt_key = %s", (key,))


def _verify_password(stored: str, plain: str) -> bool:
    if not stored:
        return False
    if stored.startswith(("pbkdf2:", "scrypt:")):
        return check_password_hash(stored, plain)
    return stored == plain


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("auth.login"))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if g.user.get("role") != "admin":
            flash("Admin access required.", "error")
            return redirect(url_for("index"))
        return view(*args, **kwargs)

    return wrapped


def user_can_access_portfolio(user_id: int, role: str, portfolio_id: int) -> bool:
    if role == "admin":
        return True
    with get_db_cursor() as (_, cur):
        cur.execute(
            "SELECT 1 FROM portfolios_users WHERE user_id = %s AND portfolio_id = %s LIMIT 1",
            (int(user_id), int(portfolio_id)),
        )
        return cur.fetchone() is not None


@bp.before_app_request
def load_logged_in_user():
    user_id = session.get("user_id")
    if user_id is None:
        g.user = None
        return
    with get_db_cursor() as (_, cur):
        cur.execute("SELECT id, name, role FROM users WHERE id = %s", (int(user_id),))
        g.user = cur.fetchone()


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        key = hashlib.sha256(f"{_client_ip()}::{username.lower()}".encode("utf-8")).hexdigest()
        wait_seconds = _is_locked(key)
        if wait_seconds > 0:
            flash(f"Too many failed attempts. Try again in {wait_seconds} seconds.", "error")
            return render_template("login.html")

        with get_db_cursor(commit=True) as (_, cur):
            cur.execute("SELECT id, name, password, role FROM users WHERE name = %s", (username,))
            user = cur.fetchone()
            if user and _verify_password(str(user["password"]), password):
                # Seamless upgrade from plaintext to hash on successful login.
                if not str(user["password"]).startswith(("pbkdf2:", "scrypt:")):
                    cur.execute(
                        "UPDATE users SET password = %s WHERE id = %s",
                        (generate_password_hash(password), int(user["id"])),
                    )
                session.clear()
                session["user_id"] = int(user["id"])
                _clear_failed(key)
                return redirect(url_for("index"))

        _record_failed(key)
        flash("Invalid username or password.", "error")

    return render_template("login.html")


@bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
