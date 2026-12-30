import os
import logging
import secrets

from flask import Flask, g, redirect, render_template, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from . import admin, analytics, auth
from .auth import login_required
from .db_access import get_db_cursor
from .security import apply_security_config, install_csrf, install_response_headers


def _configure_logging() -> None:
    root = logging.getLogger()
    if root.handlers:
        return
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
    )


def create_app() -> Flask:
    _configure_logging()
    app = Flask(__name__, template_folder="templates", static_folder="static")
    secret_key = os.getenv("FLASK_SECRET_KEY")
    if not secret_key:
        if os.getenv("FLASK_ENV", "development").lower() == "production":
            raise RuntimeError("FLASK_SECRET_KEY must be configured in production.")
        secret_key = secrets.token_urlsafe(48)
    app.config["SECRET_KEY"] = secret_key
    apply_security_config(app)
    install_csrf(app, exempt_endpoints={"health"})
    install_response_headers(app)

    if os.getenv("USE_PROXY_FIX", "0").strip() in {"1", "true", "yes", "on"}:
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=int(os.getenv("PROXY_FIX_X_FOR", "1")),
            x_proto=int(os.getenv("PROXY_FIX_X_PROTO", "1")),
            x_host=int(os.getenv("PROXY_FIX_X_HOST", "1")),
        )

    app.register_blueprint(auth.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(analytics.bp)

    @app.route("/")
    @login_required
    def index():
        if g.user["role"] == "basic":
            return redirect(url_for("analytics.reports"))
        with get_db_cursor() as (_, cur):
            if g.user["role"] == "admin":
                cur.execute("SELECT id, portfolio_name FROM portfolios ORDER BY portfolio_name")
            else:
                cur.execute(
                    """
                    SELECT p.id, p.portfolio_name
                    FROM portfolios p
                    JOIN portfolios_users pu ON pu.portfolio_id = p.id
                    WHERE pu.user_id = %s
                    ORDER BY p.portfolio_name
                    """,
                    (int(g.user["id"]),),
                )
            portfolios = cur.fetchall()
        return render_template("index.html", portfolios=portfolios)

    @app.route("/health")
    def health():
        return {"status": "ok"}

    @app.route("/login-required")
    def login_required_redirect():
        return redirect(url_for("auth.login"))

    return app
