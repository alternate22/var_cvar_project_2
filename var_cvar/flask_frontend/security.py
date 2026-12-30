import os
import secrets
from typing import Iterable

from flask import abort, request, session


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def apply_security_config(app) -> None:
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = os.getenv("SESSION_COOKIE_SAMESITE", "Lax")
    # Local HTTP remains usable; production sessions require HTTPS by default.
    production = os.getenv("FLASK_ENV", "development").lower() == "production"
    app.config["SESSION_COOKIE_SECURE"] = _env_bool("SESSION_COOKIE_SECURE", production)
    app.config["PERMANENT_SESSION_LIFETIME"] = int(os.getenv("SESSION_MAX_AGE_SECONDS", "28800"))
    app.config["SESSION_REFRESH_EACH_REQUEST"] = True

    # Optional host allowlist for cloud deployment.
    trusted = os.getenv("TRUSTED_HOSTS", "").strip()
    if trusted:
        app.config["TRUSTED_HOSTS"] = [h.strip() for h in trusted.split(",") if h.strip()]
    elif production:
        raise RuntimeError("TRUSTED_HOSTS must be configured in production.")


def install_csrf(app, exempt_endpoints: Iterable[str] | None = None) -> None:
    exempt = set(exempt_endpoints or [])

    @app.context_processor
    def csrf_context():
        return {"csrf_token": get_csrf_token}

    @app.before_request
    def csrf_protect():
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return
        if request.endpoint in exempt:
            return
        sent = request.form.get("_csrf_token", "")
        if not sent or sent != session.get("_csrf_token"):
            abort(400, description="Invalid CSRF token.")


def get_csrf_token() -> str:
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def install_response_headers(app) -> None:
    @app.after_request
    def set_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'")
        if request.is_secure:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return resp
