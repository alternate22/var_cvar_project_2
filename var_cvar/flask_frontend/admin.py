import csv
import io
import math
from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, send_file, url_for
from psycopg2 import IntegrityError
from werkzeug.security import generate_password_hash

from var_cvar.csv_import import import_manual_portfolio_csv, portfolio_csv_schema
from var_cvar.database import get_portfolio_audit_price_history

from .auth import admin_required
from .db_access import get_db_cursor

bp = Blueprint("admin", __name__, url_prefix="/admin")


def _price_values():
    observation_date = date.fromisoformat(request.form.get("date", ""))
    price = float(request.form.get("closing_price", ""))
    if not math.isfinite(price) or price <= 0:
        raise ValueError("Closing price must be finite and positive.")
    return observation_date, price


def _price_security(cur, security_id):
    cur.execute("SELECT id, code, security_name, price_source FROM securities WHERE id=%s AND lower(asset_class) <> 'cash'", (security_id,))
    return cur.fetchone()


def _price_portfolios(cur, security_id):
    cur.execute("""SELECT p.portfolio_name FROM portfolios p
                   JOIN portfolio_securities ps ON ps.portfolio_id=p.id
                   WHERE ps.security_id=%s ORDER BY p.portfolio_name""", (security_id,))
    return [row["portfolio_name"] for row in cur.fetchall()]


@bp.route("/price-observations")
@admin_required
def price_observations():
    security_id = request.args.get("security_id", type=int)
    date_text = request.args.get("date", "").strip()
    observation_date = None
    if date_text:
        try:
            observation_date = date.fromisoformat(date_text)
        except ValueError:
            flash("Enter a valid observation date.", "error")
            return redirect(url_for("admin.price_observations", security_id=security_id))
    with get_db_cursor() as (_, cur):
        securities = _all_securities(cur)
        security = _price_security(cur, security_id) if security_id else None
        rows, portfolios = [], []
        if security:
            portfolios = _price_portfolios(cur, security_id)
            cur.execute("""SELECT id,date,closing_price FROM prices
                           WHERE security_id=%s AND (%s::date IS NULL OR date=%s)
                           ORDER BY date DESC LIMIT 100""",
                        (security_id, observation_date, observation_date))
            rows = cur.fetchall()
        elif security_id:
            flash("Security not found.", "error")
    return render_template("admin_price_observations.html", securities=securities, security=security,
                           portfolios=portfolios, rows=rows, selected_date=date_text)


@bp.route("/price-observations/new/<int:security_id>", methods=["GET", "POST"])
@admin_required
def price_observation_new(security_id):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        security = _price_security(cur, security_id)
        if not security:
            flash("Security not found.", "error")
            return redirect(url_for("admin.price_observations"))
        portfolios = _price_portfolios(cur, security_id)
        row = dict(request.form) if request.method == "POST" else {"date": request.args.get("date", "")}
        if request.method == "POST":
            try:
                day, price = _price_values()
                cur.execute("""INSERT INTO prices(security_id,date,closing_price)
                               VALUES (%s,%s,%s) ON CONFLICT (security_id,date) DO NOTHING RETURNING id""",
                            (security_id, day, price))
                if cur.fetchone():
                    flash("Price observation added.", "ok")
                    return redirect(url_for("admin.price_observations", security_id=security_id, date=day))
                flash("An observation already exists for that security and date. Edit it instead.", "error")
            except (ValueError, TypeError):
                flash("Enter a valid date and a finite positive closing price.", "error")
    return render_template("admin_price_observation_form.html", mode="new", security=security, portfolios=portfolios, row=row)


@bp.route("/price-observations/<int:price_id>/edit", methods=["GET", "POST"])
@admin_required
def price_observation_edit(price_id):
    try:
        with get_db_cursor(commit=request.method == "POST") as (_, cur):
            cur.execute("SELECT * FROM prices WHERE id=%s", (price_id,))
            existing = cur.fetchone()
            if not existing:
                flash("Observation not found.", "error")
                return redirect(url_for("admin.price_observations"))
            security = _price_security(cur, existing["security_id"])
            if not security:
                flash("Security not found or is cash.", "error")
                return redirect(url_for("admin.price_observations"))
            portfolios = _price_portfolios(cur, security["id"])
            row = dict(request.form) if request.method == "POST" else existing
            if request.method == "POST":
                try:
                    day, price = _price_values()
                except (ValueError, TypeError):
                    flash("Enter a valid date and a finite positive closing price.", "error")
                else:
                    cur.execute("""UPDATE prices SET date=%s,closing_price=%s
                                   WHERE id=%s AND date=%s AND closing_price=%s
                                   RETURNING id""",
                                (day,price,price_id,request.form.get("original_date"),
                                 request.form.get("original_price")))
                    if cur.fetchone():
                        flash("Price observation updated.", "ok")
                        return redirect(url_for("admin.price_observations", security_id=security["id"], date=day))
                    flash("This observation changed since you opened it. Reload before editing.", "error")
                    return redirect(url_for("admin.price_observation_edit", price_id=price_id))
        return render_template("admin_price_observation_form.html", mode="edit", security=security,
                               portfolios=portfolios, row=row, existing=existing)
    except IntegrityError:
        flash("An observation already exists for that security and date; no change was saved.", "error")
        return redirect(url_for("admin.price_observation_edit", price_id=price_id))


@bp.route("/price-observations/<int:price_id>/delete", methods=["GET", "POST"])
@admin_required
def price_observation_delete(price_id):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        cur.execute("""SELECT p.*,s.code,s.security_name FROM prices p
                       JOIN securities s ON s.id=p.security_id WHERE p.id=%s""", (price_id,))
        row = cur.fetchone()
        if not row:
            flash("Observation not found.", "error")
            return redirect(url_for("admin.price_observations"))
        portfolios = _price_portfolios(cur, row["security_id"])
        if request.method == "POST":
            cur.execute("""DELETE FROM prices WHERE id=%s AND date=%s AND closing_price=%s RETURNING id""",
                        (price_id,request.form.get("original_date"),request.form.get("original_price")))
            if cur.fetchone():
                flash("Price observation deleted.", "ok")
            else:
                flash("This observation changed since confirmation. No deletion was made.", "error")
            return redirect(url_for("admin.price_observations", security_id=row["security_id"]))
    return render_template("admin_price_observation_delete.html", row=row, portfolios=portfolios)


def _safe_filename(value: str) -> str:
    result = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value.strip())
    return result.strip("_") or "portfolio"


def _all_portfolios(cur):
    cur.execute("SELECT id, portfolio_name FROM portfolios ORDER BY portfolio_name")
    return cur.fetchall()


def _all_currencies(cur):
    cur.execute("SELECT id, name FROM currencies ORDER BY name")
    return cur.fetchall()


def _all_securities(cur):
    cur.execute("SELECT id, code, security_name FROM securities WHERE lower(asset_class) <> 'cash' ORDER BY code")
    return cur.fetchall()


def _portfolio_security_id(cur, portfolio_id: int, security_id: int) -> int:
    """Return the normalized portfolio/security relationship, creating it if needed."""
    cur.execute(
        """INSERT INTO portfolio_securities(portfolio_id,security_id) VALUES (%s,%s)
           ON CONFLICT (portfolio_id,security_id) DO UPDATE SET portfolio_id=EXCLUDED.portfolio_id
           RETURNING id""",
        (portfolio_id, security_id),
    )
    return int(cur.fetchone()["id"])


def _sync_users_id_sequence(cur):
    cur.execute(
        """
        SELECT setval(
            pg_get_serial_sequence('users', 'id'),
            COALESCE((SELECT MAX(id) FROM users), 0) + 1,
            false
        )
        """
    )


def _selected_portfolio_ids(portfolios, raw_values):
    allowed = {int(p["id"]) for p in portfolios}
    selected = []
    for raw in raw_values:
        try:
            pid = int(raw)
        except Exception:
            continue
        if pid in allowed:
            selected.append(pid)
    return selected


def _resolve_security_currency_id(currency_id_raw: str):
    if not currency_id_raw:
        raise ValueError("Currency is required for every security.")
    return int(currency_id_raw)


def _portfolio_form_values():
    values = (
        request.form.get("portfolio_name", "").strip(),
        int(request.form.get("currency_id")),
        float(request.form.get("management_fee") or 0),
        float(request.form.get("administration_fee") or 0),
        float(request.form.get("number_of_days") or 0),
        float(request.form.get("rows_to_keep") or 0),
        float(request.form.get("confidence_level") or 0.99),
        int(request.form.get("trading_days_per_year") or 252),
        int(request.form.get("window_6m_observations") or 126),
        int(request.form.get("window_1y_observations") or 252),
        int(request.form.get("window_2y_observations") or 504),
    )
    effective_from = date.fromisoformat(request.form.get("effective_from", date.today().isoformat()))
    return (*values, effective_from)


def _security_form_values():
    values = {
        "code": request.form.get("code", "").strip().upper(),
        "provider_symbol": request.form.get("provider_symbol", "").strip(),
        "asset_class": request.form.get("asset_class", "other").strip().lower(),
        "price_source": request.form.get("price_source", "provider").strip().lower(),
        "effective_from": date.fromisoformat(request.form.get("effective_from", date.today().isoformat())),
        "security_name": request.form.get("security_name", request.form.get("code", "").strip().upper()).strip(),
        "currency_id_raw": request.form.get("currency_id", "").strip(),
    }
    return values


def _security_form_row(form_values: dict, security_id: int | None = None):
    row = {
        "code": form_values["code"],
        "provider_symbol": form_values["provider_symbol"],
        "asset_class": form_values["asset_class"],
        "price_source": form_values["price_source"],
        "effective_from": form_values["effective_from"],
        "security_name": form_values["security_name"],
        "currency_id": form_values["currency_id_raw"],
    }
    if security_id is not None:
        row["id"] = security_id
    return row


def _position_form_values():
    portfolio_id = int(request.form.get("portfolio_id"))
    security_id = int(request.form.get("security_id"))
    position_date = date.fromisoformat(request.form.get("date", ""))
    nbr_lots = float(request.form.get("nbr_lots"))
    long_short = int(request.form.get("long_short"))
    if long_short not in {0, 1}:
        raise ValueError("long_short must be 1 or 0.")
    return portfolio_id, security_id, position_date, nbr_lots, long_short


def _position_form_row(position_id: int | None = None):
    row = {
        "portfolio_id": request.form.get("portfolio_id"),
        "security_id": request.form.get("security_id"),
        "date": request.form.get("date"),
        "nbr_lots": request.form.get("nbr_lots"),
        "long_short": request.form.get("long_short"),
    }
    if position_id is not None:
        row["id"] = position_id
    return row


def _nav_data_form_values():
    return (
        int(request.form.get("portfolio_id")),
        request.form.get("nav_date"),
        float(request.form.get("total_assets_euros_pc") or 0),
        float(request.form.get("liabilities_pc") or 0),
    )


def _valuation_input_form_values():
    return (
        int(request.form.get("portfolio_id")),
        request.form.get("valuation_date"),
        float(request.form.get("unrealised_results_pc") or 0),
    )


def _fetch_row_or_redirect(cur, query: str, params: tuple, not_found_message: str, redirect_endpoint: str):
    cur.execute(query, params)
    row = cur.fetchone()
    if not row:
        flash(not_found_message, "error")
        return None, redirect(url_for(redirect_endpoint))
    return row, None


def _execute_delete_and_redirect(
    cur,
    delete_query: str,
    params: tuple,
    success_message: str,
    redirect_endpoint: str,
    blocked_message: str | None = None,
):
    if blocked_message is not None:
        try:
            cur.execute(delete_query, params)
            flash(success_message, "ok")
        except Exception:
            flash(blocked_message, "error")
    else:
        cur.execute(delete_query, params)
        flash(success_message, "ok")
    return redirect(url_for(redirect_endpoint))


@bp.route("/users")
@admin_required
def users():
    with get_db_cursor() as (_, cur):
        cur.execute("SELECT id, name, role FROM users ORDER BY id")
        users_rows = cur.fetchall()
        cur.execute("SELECT user_id, portfolio_id FROM portfolios_users")
        assignments = {}
        for row in cur.fetchall():
            assignments.setdefault(int(row["user_id"]), set()).add(int(row["portfolio_id"]))
    return render_template("admin_users.html", users=users_rows, assignments=assignments)


@bp.route("/users/new", methods=["GET", "POST"])
@admin_required
def users_new():
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            role = request.form.get("role", "basic").strip()
            password = request.form.get("password", "").strip()
            selected_portfolios = _selected_portfolio_ids(portfolios, request.form.getlist("portfolio_ids"))
            if not name or role not in {"admin", "basic", "standard"} or not password:
                flash("Name, role and password are required.", "error")
                return render_template(
                    "admin_users_form.html",
                    mode="new",
                    user=None,
                    portfolios=portfolios,
                    selected=selected_portfolios,
                )

            try:
                _sync_users_id_sequence(cur)
                cur.execute(
                    "INSERT INTO users(name, password, role) VALUES (%s, %s, %s) RETURNING id",
                    (name, generate_password_hash(password), role),
                )
                user_id = int(cur.fetchone()["id"])
                for pid in selected_portfolios:
                    cur.execute(
                        "INSERT INTO portfolios_users(user_id, portfolio_id) VALUES (%s, %s)",
                        (user_id, pid),
                    )
                flash("User created.", "ok")
                return redirect(url_for("admin.users"))
            except Exception as exc:
                flash(f"Could not create user: {exc}", "error")
                return render_template(
                    "admin_users_form.html",
                    mode="new",
                    user={"name": name, "role": role},
                    portfolios=portfolios,
                    selected=selected_portfolios,
                )

    return render_template("admin_users_form.html", mode="new", user=None, portfolios=portfolios, selected=[])


@bp.route("/users/<int:user_id>/edit", methods=["GET", "POST"])
@admin_required
def users_edit(user_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        cur.execute("SELECT id, name, role FROM users WHERE id = %s", (user_id,))
        user = cur.fetchone()
        if not user:
            flash("User not found.", "error")
            return redirect(url_for("admin.users"))

        cur.execute("SELECT portfolio_id FROM portfolios_users WHERE user_id = %s", (user_id,))
        selected = [int(r["portfolio_id"]) for r in cur.fetchall()]

        if request.method == "POST":
            name = request.form.get("name", "").strip()
            role = request.form.get("role", "basic").strip()
            password = request.form.get("password", "").strip()
            selected = _selected_portfolio_ids(portfolios, request.form.getlist("portfolio_ids"))
            if not name or role not in {"admin", "basic", "standard"}:
                flash("Name and valid role are required.", "error")
                return render_template(
                    "admin_users_form.html",
                    mode="edit",
                    user=user,
                    portfolios=portfolios,
                    selected=selected,
                )

            try:
                cur.execute("UPDATE users SET name = %s, role = %s WHERE id = %s", (name, role, user_id))
                if password:
                    cur.execute("UPDATE users SET password = %s WHERE id = %s", (generate_password_hash(password), user_id))

                cur.execute("DELETE FROM portfolios_users WHERE user_id = %s", (user_id,))
                for pid in selected:
                    cur.execute(
                        "INSERT INTO portfolios_users(user_id, portfolio_id) VALUES (%s, %s)",
                        (user_id, pid),
                    )
                flash("User updated.", "ok")
                return redirect(url_for("admin.users"))
            except Exception as exc:
                flash(f"Could not update user: {exc}", "error")
                user = {"id": user_id, "name": name, "role": role}
                return render_template(
                    "admin_users_form.html",
                    mode="edit",
                    user=user,
                    portfolios=portfolios,
                    selected=selected,
                )

    return render_template("admin_users_form.html", mode="edit", user=user, portfolios=portfolios, selected=selected)


@bp.route("/users/<int:user_id>/delete", methods=["GET", "POST"])
@admin_required
def users_delete(user_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        user, response = _fetch_row_or_redirect(
            cur,
            "SELECT id, name, role FROM users WHERE id = %s",
            (user_id,),
            "User not found.",
            "admin.users",
        )
        if response:
            return response

        if request.method == "POST":
            cur.execute("DELETE FROM portfolios_users WHERE user_id = %s", (user_id,))
            return _execute_delete_and_redirect(
                cur,
                "DELETE FROM users WHERE id = %s",
                (user_id,),
                "User deleted.",
                "admin.users",
            )

    return render_template("admin_confirm_delete.html", title="Delete User", object_name=user["name"])


@bp.route("/portfolios")
@admin_required
def portfolios():
    with get_db_cursor() as (_, cur):
        cur.execute(
            """
            SELECT p.*,c.name AS currency_name,b.code AS benchmark_code FROM portfolios p
            LEFT JOIN currencies c ON c.id=p.currency_id
            LEFT JOIN LATERAL (
                SELECT s.code FROM (
                    SELECT security_id FROM portfolio_benchmarks
                    WHERE portfolio_id=p.id AND effective_from<=CURRENT_DATE
                    ORDER BY effective_from DESC LIMIT 1
                ) pb LEFT JOIN securities s ON s.id=pb.security_id
            ) b ON TRUE
            ORDER BY p.id
            """
        )
        rows = cur.fetchall()
    return render_template("admin_portfolios.html", rows=rows)


@bp.route("/currencies")
@admin_required
def currencies():
    with get_db_cursor() as (_, cur):
        cur.execute("SELECT id, name, country FROM currencies ORDER BY name")
        rows = cur.fetchall()
    return render_template("admin_currencies.html", rows=rows)


@bp.route("/currencies/new", methods=["GET", "POST"])
@admin_required
def currencies_new():
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        if request.method == "POST":
            name = request.form.get("name", "").strip().upper()
            country = request.form.get("country", "").strip()
            if not name or not country:
                flash("Name and country are required.", "error")
                return render_template("admin_currencies_form.html", mode="new", row={"name": name, "country": country})
            try:
                cur.execute(
                    "INSERT INTO currencies(name, country) VALUES (%s, %s)",
                    (name, country),
                )
                flash("Currency created.", "ok")
                return redirect(url_for("admin.currencies"))
            except Exception as exc:
                flash(f"Could not create currency: {exc}", "error")
                return render_template("admin_currencies_form.html", mode="new", row={"name": name, "country": country})
    return render_template("admin_currencies_form.html", mode="new", row=None)


@bp.route("/currencies/<int:currency_id>/edit", methods=["GET", "POST"])
@admin_required
def currencies_edit(currency_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        cur.execute("SELECT id, name, country FROM currencies WHERE id = %s", (currency_id,))
        row = cur.fetchone()
        if not row:
            flash("Currency not found.", "error")
            return redirect(url_for("admin.currencies"))

        if request.method == "POST":
            name = request.form.get("name", "").strip().upper()
            country = request.form.get("country", "").strip()
            if not name or not country:
                flash("Name and country are required.", "error")
                return render_template("admin_currencies_form.html", mode="edit", row={"id": currency_id, "name": name, "country": country})
            try:
                cur.execute(
                    "UPDATE currencies SET name=%s, country=%s WHERE id=%s",
                    (name, country, currency_id),
                )
                flash("Currency updated.", "ok")
                return redirect(url_for("admin.currencies"))
            except Exception as exc:
                flash(f"Could not update currency: {exc}", "error")
                return render_template("admin_currencies_form.html", mode="edit", row={"id": currency_id, "name": name, "country": country})

    return render_template("admin_currencies_form.html", mode="edit", row=row)


@bp.route("/currencies/<int:currency_id>/delete", methods=["GET", "POST"])
@admin_required
def currencies_delete(currency_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        row, response = _fetch_row_or_redirect(
            cur,
            "SELECT id, name FROM currencies WHERE id = %s",
            (currency_id,),
            "Currency not found.",
            "admin.currencies",
        )
        if response:
            return response
        if request.method == "POST":
            return _execute_delete_and_redirect(
                cur,
                "DELETE FROM currencies WHERE id = %s",
                (currency_id,),
                "Currency deleted.",
                "admin.currencies",
                blocked_message="Currency cannot be deleted because it is referenced by other records.",
            )

    return render_template("admin_confirm_delete.html", title="Delete Currency", object_name=row["name"])


@bp.route("/portfolios/new", methods=["GET", "POST"])
@admin_required
def portfolios_new():
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        currencies = _all_currencies(cur)
        securities = _all_securities(cur)
        if request.method == "POST":
            values = _portfolio_form_values()
            cur.execute(
                """
                INSERT INTO portfolios(portfolio_name,currency_id)
                VALUES (%s,%s)
                RETURNING id
                """, values[:2],
            )
            portfolio_id = int(cur.fetchone()["id"])
            benchmark_security_id = request.form.get("benchmark_security_id", "").strip()
            benchmark_date = date.fromisoformat(
                request.form.get("benchmark_effective_from", date.today().isoformat()))
            if benchmark_security_id:
                cur.execute(
                    """INSERT INTO portfolio_benchmarks(portfolio_id,effective_from,security_id)
                       VALUES (%s,%s,%s)
                       ON CONFLICT (portfolio_id,effective_from)
                       DO UPDATE SET security_id=EXCLUDED.security_id""",
                    (portfolio_id, benchmark_date, int(benchmark_security_id)),
                )
            flash("Portfolio created.", "ok")
            return redirect(url_for("admin.portfolios"))

    return render_template("admin_portfolios_form.html", mode="new", row=None, currencies=currencies, securities=securities, today=date.today().isoformat())


@bp.route("/portfolios/<int:portfolio_id>/edit", methods=["GET", "POST"])
@admin_required
def portfolios_edit(portfolio_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        currencies = _all_currencies(cur)
        securities = _all_securities(cur)
        cur.execute(
            "SELECT p.*,CURRENT_DATE AS effective_from FROM portfolios p WHERE p.id=%s", (portfolio_id,),
        )
        row = cur.fetchone()
        if not row:
            flash("Portfolio not found.", "error")
            return redirect(url_for("admin.portfolios"))
        row = dict(row)

        cur.execute(
            """SELECT security_id FROM portfolio_benchmarks
               WHERE portfolio_id=%s AND effective_from<=CURRENT_DATE
               ORDER BY effective_from DESC LIMIT 1""",
            (portfolio_id,),
        )
        benchmark_row = cur.fetchone()
        row["benchmark_security_id"] = benchmark_row["security_id"] if benchmark_row else None

        if request.method == "POST":
            values = _portfolio_form_values()
            cur.execute(
                """
                UPDATE portfolios
                SET portfolio_name=%s, currency_id=%s
                WHERE id=%s
                """,
                (values[0], values[1], portfolio_id),
            )
            benchmark_raw = request.form.get("benchmark_security_id", "").strip()
            benchmark_date = date.fromisoformat(
                request.form.get("benchmark_effective_from", date.today().isoformat()))
            cur.execute(
                """INSERT INTO portfolio_benchmarks(portfolio_id,effective_from,security_id)
                   VALUES (%s,%s,%s)
                   ON CONFLICT (portfolio_id,effective_from)
                   DO UPDATE SET security_id=EXCLUDED.security_id""",
                (portfolio_id, benchmark_date, int(benchmark_raw) if benchmark_raw else None),
            )
            flash("Portfolio updated.", "ok")
            return redirect(url_for("admin.portfolios"))

    return render_template("admin_portfolios_form.html", mode="edit", row=row, currencies=currencies, securities=securities, today=date.today().isoformat())


@bp.route("/portfolios/<int:portfolio_id>/delete", methods=["GET", "POST"])
@admin_required
def portfolios_delete(portfolio_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        row, response = _fetch_row_or_redirect(
            cur,
            "SELECT id, portfolio_name FROM portfolios WHERE id = %s",
            (portfolio_id,),
            "Portfolio not found.",
            "admin.portfolios",
        )
        if response:
            return response

        if request.method == "POST":
            return _execute_delete_and_redirect(
                cur,
                "DELETE FROM portfolios WHERE id = %s",
                (portfolio_id,),
                "Portfolio deleted.",
                "admin.portfolios",
                blocked_message="Portfolio cannot be deleted because it is referenced by other records.",
            )

    return render_template("admin_confirm_delete.html", title="Delete Portfolio", object_name=row["portfolio_name"])


@bp.route("/securities")
@admin_required
def securities():
    with get_db_cursor() as (_, cur):
        cur.execute(
            """
            SELECT s.*, c.name AS currency_name
            FROM securities s
            LEFT JOIN currencies c ON c.id = s.currency_id
            ORDER BY s.id
            """
        )
        rows = cur.fetchall()
    return render_template("admin_securities.html", rows=rows)


@bp.route("/securities/new", methods=["GET", "POST"])
@admin_required
def securities_new():
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        currencies = _all_currencies(cur)
        if request.method == "POST":
            form_values = _security_form_values()
            if form_values["asset_class"] == "cash":
                flash("Cash is a portfolio amount. Use Cash Balances instead of creating a security.", "error")
                return render_template("admin_securities_form.html", mode="new", row=_security_form_row(form_values), currencies=currencies, today=date.today().isoformat())

            try:
                currency_id = _resolve_security_currency_id(form_values["currency_id_raw"])
            except ValueError as exc:
                flash(str(exc), "error")
                row = _security_form_row(form_values)
                return render_template("admin_securities_form.html", mode="new", row=row, currencies=currencies, today=date.today().isoformat())

            cur.execute(
                """
                INSERT INTO securities(code, asset_class, price_source, security_name, currency_id, provider_symbol)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    form_values["code"],
                    form_values["asset_class"],
                    form_values["price_source"],
                    form_values["security_name"],
                    currency_id,
                    form_values["provider_symbol"] or None,
                ),
            )
            flash("Security created.", "ok")
            return redirect(url_for("admin.securities"))

    return render_template("admin_securities_form.html", mode="new", row=None, currencies=currencies, today=date.today().isoformat())


@bp.route("/securities/<int:security_id>/edit", methods=["GET", "POST"])
@admin_required
def securities_edit(security_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        currencies = _all_currencies(cur)
        cur.execute("SELECT * FROM securities WHERE id = %s", (security_id,))
        row = cur.fetchone()
        if not row:
            flash("Security not found.", "error")
            return redirect(url_for("admin.securities"))

        if request.method == "POST":
            form_values = _security_form_values()
            if form_values["asset_class"] == "cash":
                flash("Cash is a portfolio amount. Use Cash Balances instead of creating a security.", "error")
                return render_template("admin_securities_form.html", mode="edit", row=_security_form_row(form_values, security_id=security_id), currencies=currencies, today=date.today().isoformat())

            try:
                currency_id = _resolve_security_currency_id(form_values["currency_id_raw"])
            except ValueError as exc:
                flash(str(exc), "error")
                row = _security_form_row(form_values, security_id=security_id)
                return render_template("admin_securities_form.html", mode="edit", row=row, currencies=currencies, today=date.today().isoformat())

            cur.execute(
                """
                UPDATE securities
                SET code=%s, asset_class=%s, price_source=%s, security_name=%s, currency_id=%s, provider_symbol=%s
                WHERE id=%s
                """,
                (
                    form_values["code"],
                    form_values["asset_class"],
                    form_values["price_source"],
                    form_values["security_name"],
                    currency_id,
                    form_values["provider_symbol"] or None,
                    security_id,
                ),
            )
            flash("Security updated.", "ok")
            return redirect(url_for("admin.securities"))

    return render_template("admin_securities_form.html", mode="edit", row=row, currencies=currencies, today=date.today().isoformat())


@bp.route("/securities/<int:security_id>/delete", methods=["GET", "POST"])
@admin_required
def securities_delete(security_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        row, response = _fetch_row_or_redirect(
            cur,
            "SELECT id, code FROM securities WHERE id = %s",
            (security_id,),
            "Security not found.",
            "admin.securities",
        )
        if response:
            return response

        if request.method == "POST":
            return _execute_delete_and_redirect(
                cur,
                "DELETE FROM securities WHERE id = %s",
                (security_id,),
                "Security deleted.",
                "admin.securities",
                blocked_message="Security cannot be deleted because it is referenced by other records.",
            )

    return render_template("admin_confirm_delete.html", title="Delete Security", object_name=row["code"])


@bp.route("/positions")
@admin_required
def positions():
    with get_db_cursor() as (_, cur):
        cur.execute(
            """
            SELECT pp.id, ps.portfolio_id, p.portfolio_name, ps.security_id, s.code AS security_code,
                   pp.effective_from AS date, pp.nbr_lots, pp.long_short
            FROM portfolio_positions pp JOIN portfolio_securities ps ON ps.id=pp.portfolio_security_id
            JOIN portfolios p ON p.id=ps.portfolio_id JOIN securities s ON s.id=ps.security_id
            ORDER BY pp.effective_from DESC, pp.id DESC
            """
        )
        rows = cur.fetchall()
    return render_template("admin_positions.html", rows=rows)


@bp.route("/positions/new", methods=["GET", "POST"])
@admin_required
def positions_new():
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        securities = _all_securities(cur)
        if request.method == "POST":
            try:
                portfolio_id, security_id, position_date, nbr_lots, long_short = _position_form_values()
            except Exception as exc:
                flash(f"Invalid input: {exc}", "error")
                row = _position_form_row()
                return render_template(
                    "admin_positions_form.html",
                    mode="new",
                    row=row,
                    portfolios=portfolios,
                    securities=securities,
                )

            cur.execute(
                """
                INSERT INTO portfolio_positions(portfolio_security_id, effective_from, nbr_lots, long_short)
                VALUES (%s, %s, %s, %s)
                """,
                (_portfolio_security_id(cur, portfolio_id, security_id), position_date, nbr_lots, long_short),
            )
            flash("Position created.", "ok")
            return redirect(url_for("admin.positions"))

    return render_template("admin_positions_form.html", mode="new", row=None, portfolios=portfolios, securities=securities)


@bp.route("/positions/<int:position_id>/edit", methods=["GET", "POST"])
@admin_required
def positions_edit(position_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        securities = _all_securities(cur)
        cur.execute("""SELECT pp.*,ps.portfolio_id,ps.security_id,pp.effective_from AS date FROM portfolio_positions pp
                       JOIN portfolio_securities ps ON ps.id=pp.portfolio_security_id WHERE pp.id=%s""", (position_id,))
        row = cur.fetchone()
        if not row:
            flash("Position not found.", "error")
            return redirect(url_for("admin.positions"))

        if request.method == "POST":
            try:
                portfolio_id, security_id, position_date, nbr_lots, long_short = _position_form_values()
            except Exception as exc:
                flash(f"Invalid input: {exc}", "error")
                row = _position_form_row(position_id=position_id)
                return render_template(
                    "admin_positions_form.html",
                    mode="edit",
                    row=row,
                    portfolios=portfolios,
                    securities=securities,
                )

            cur.execute(
                """
                UPDATE portfolio_positions
                SET portfolio_security_id=%s, effective_from=%s, nbr_lots=%s, long_short=%s
                WHERE id=%s
                """,
                (_portfolio_security_id(cur, portfolio_id, security_id), position_date, nbr_lots, long_short, position_id),
            )
            flash("Position updated.", "ok")
            return redirect(url_for("admin.positions"))

    return render_template("admin_positions_form.html", mode="edit", row=row, portfolios=portfolios, securities=securities)


@bp.route("/positions/<int:position_id>/delete", methods=["GET", "POST"])
@admin_required
def positions_delete(position_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        row, response = _fetch_row_or_redirect(
            cur,
            """
            SELECT pp.id, p.portfolio_name, s.code AS security_code, pp.effective_from AS date
            FROM portfolio_positions pp JOIN portfolio_securities ps ON ps.id=pp.portfolio_security_id
            JOIN portfolios p ON p.id=ps.portfolio_id JOIN securities s ON s.id=ps.security_id
            WHERE pp.id = %s
            """,
            (position_id,),
            "Position not found.",
            "admin.positions",
        )
        if response:
            return response

        if request.method == "POST":
            return _execute_delete_and_redirect(
                cur,
                "DELETE FROM portfolio_positions WHERE id = %s",
                (position_id,),
                "Position deleted.",
                "admin.positions",
            )

    label = f"{row['portfolio_name']} / {row['security_code']} / {row['date']}"
    return render_template("admin_confirm_delete.html", title="Delete Position", object_name=label)


@bp.route("/cash-balances")
@admin_required
def cash_balances():
    with get_db_cursor() as (_, cur):
        cur.execute(
            """SELECT cb.id,cb.portfolio_id,p.portfolio_name,cb.date,cb.amount
               FROM portfolio_cash_balances cb JOIN portfolios p ON p.id=cb.portfolio_id
               ORDER BY cb.date DESC,p.portfolio_name"""
        )
        rows = cur.fetchall()
    return render_template("admin_cash_balances.html", rows=rows)


@bp.route("/cash-balances/new", methods=["GET", "POST"])
@admin_required
def cash_balances_new():
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        if request.method == "POST":
            try:
                portfolio_id = int(request.form.get("portfolio_id", ""))
                if portfolio_id not in {int(p["id"]) for p in portfolios}:
                    raise ValueError("Select an existing portfolio.")
                balance_date = date.fromisoformat(request.form.get("date", ""))
                amount = float(request.form.get("amount", ""))
                if not math.isfinite(amount):
                    raise ValueError("Amount must be finite.")
                cur.execute(
                    """INSERT INTO portfolio_cash_balances(portfolio_id,date,amount)
                       VALUES (%s,%s,%s)
                       ON CONFLICT (portfolio_id,date) DO UPDATE SET amount=EXCLUDED.amount""",
                    (portfolio_id, balance_date, amount),
                )
                flash("Cash balance saved.", "ok")
                return redirect(url_for("admin.cash_balances"))
            except Exception as exc:
                flash(f"Could not save cash balance: {exc}", "error")
    return render_template("admin_cash_balance_form.html", mode="new", row=None, portfolios=portfolios)


@bp.route("/cash-balances/<int:balance_id>/edit", methods=["GET", "POST"])
@admin_required
def cash_balances_edit(balance_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        cur.execute("SELECT * FROM portfolio_cash_balances WHERE id=%s", (balance_id,))
        row = cur.fetchone()
        if not row:
            flash("Cash balance not found.", "error")
            return redirect(url_for("admin.cash_balances"))
        if request.method == "POST":
            try:
                portfolio_id = int(request.form.get("portfolio_id", ""))
                if portfolio_id not in {int(p["id"]) for p in portfolios}:
                    raise ValueError("Select an existing portfolio.")
                balance_date = date.fromisoformat(request.form.get("date", ""))
                amount = float(request.form.get("amount", ""))
                if not math.isfinite(amount):
                    raise ValueError("Amount must be finite.")
                cur.execute(
                    "SELECT 1 FROM portfolio_cash_balances WHERE portfolio_id=%s AND date=%s AND id<>%s",
                    (portfolio_id, balance_date, balance_id),
                )
                if cur.fetchone():
                    raise ValueError("That portfolio already has a cash amount for this date.")
                cur.execute(
                    "UPDATE portfolio_cash_balances SET portfolio_id=%s,date=%s,amount=%s WHERE id=%s",
                    (portfolio_id, balance_date, amount, balance_id),
                )
                flash("Cash balance updated.", "ok")
                return redirect(url_for("admin.cash_balances"))
            except Exception as exc:
                flash(f"Could not update cash balance: {exc}", "error")
                row = {"portfolio_id": request.form.get("portfolio_id"), "date": request.form.get("date"), "amount": request.form.get("amount")}
    return render_template("admin_cash_balance_form.html", mode="edit", row=row, portfolios=portfolios)


@bp.route("/cash-balances/<int:balance_id>/delete", methods=["GET", "POST"])
@admin_required
def cash_balances_delete(balance_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        row, response = _fetch_row_or_redirect(
            cur,
            """SELECT cb.id,cb.date,p.portfolio_name FROM portfolio_cash_balances cb
               JOIN portfolios p ON p.id=cb.portfolio_id WHERE cb.id=%s""",
            (balance_id,), "Cash balance not found.", "admin.cash_balances",
        )
        if response:
            return response
        if request.method == "POST":
            return _execute_delete_and_redirect(
                cur, "DELETE FROM portfolio_cash_balances WHERE id=%s", (balance_id,),
                "Cash balance deleted.", "admin.cash_balances",
            )
    return render_template(
        "admin_confirm_delete.html", title="Delete Cash Balance",
        object_name=f"{row['portfolio_name']} / {row['date']}",
    )


@bp.route("/positions/import", methods=["GET", "POST"])
@admin_required
def positions_import():
    id_columns = ["portfolio_id", "security_id", "date", "nbr_lots", "long_short"]
    code_columns = ["portfolio_name", "security_code", "date", "units", "long_short"]
    legacy_code_columns = ["portfolio_name", "security_code", "date", "nbr_lots", "long_short"]
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        if request.method == "POST":
            file = request.files.get("positions_file")
            if not file or not file.filename:
                flash("Please select a CSV file.", "error")
                return render_template("admin_positions_import.html")

            try:
                text = file.stream.read().decode("utf-8-sig")
                reader = csv.DictReader(io.StringIO(text))
                if not reader.fieldnames:
                    raise ValueError("CSV has no header row.")
                headers = [h.strip() for h in reader.fieldnames]
                if headers not in (id_columns, code_columns, legacy_code_columns):
                    raise ValueError(
                        "Invalid CSV headers. Use either: "
                        + ", ".join(code_columns)
                        + " or "
                        + ", ".join(id_columns)
                    )

                portfolios_by_name = {
                    str(r["portfolio_name"]): int(r["id"])
                    for r in _all_portfolios(cur)
                }
                securities_by_code = {
                    str(r["code"]).upper(): int(r["id"])
                    for r in _all_securities(cur)
                }
                valid_portfolios = set(portfolios_by_name.values())
                valid_securities = set(securities_by_code.values())
                rows_to_insert = []
                for idx, row in enumerate(reader, start=2):
                    try:
                        if headers in (code_columns, legacy_code_columns):
                            portfolio_name = str(row["portfolio_name"] or "").strip()
                            security_code = str(row["security_code"] or "").strip().upper()
                            portfolio_id = portfolios_by_name[portfolio_name]
                            security_id = securities_by_code[security_code]
                        else:
                            portfolio_id = int(str(row["portfolio_id"]).strip())
                            security_id = int(str(row["security_id"]).strip())
                        position_date = date.fromisoformat(str(row["date"]).strip())
                        units_key = "units" if headers == code_columns else "nbr_lots"
                        nbr_lots = float(str(row[units_key]).strip())
                        long_short = int(str(row["long_short"]).strip())
                    except Exception as exc:
                        raise ValueError(f"Row {idx}: invalid values ({exc})") from exc

                    if portfolio_id not in valid_portfolios:
                        raise ValueError(f"Row {idx}: portfolio_id {portfolio_id} not found.")
                    if security_id not in valid_securities:
                        raise ValueError(f"Row {idx}: security_id {security_id} not found.")
                    if long_short not in {0, 1}:
                        raise ValueError(f"Row {idx}: long_short must be 1 or 0.")

                    rows_to_insert.append((portfolio_id, security_id, position_date, nbr_lots, long_short))

                if not rows_to_insert:
                    raise ValueError("CSV contains no data rows.")

                for rec in rows_to_insert:
                    cur.execute(
                        """
                        INSERT INTO portfolio_positions(portfolio_security_id, effective_from, nbr_lots, long_short)
                        VALUES (%s, %s, %s, %s)
                        """,
                        (_portfolio_security_id(cur, rec[0], rec[1]), rec[2], rec[3], rec[4]),
                    )
                flash(f"Imported {len(rows_to_insert)} position rows.", "ok")
                return redirect(url_for("admin.positions"))
            except Exception as exc:
                flash(f"CSV import failed: {exc}", "error")
                return render_template("admin_positions_import.html")

    return render_template("admin_positions_import.html")


@bp.route("/portfolio-data/import", methods=["GET", "POST"])
@admin_required
def portfolio_data_import():
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        schemas = [portfolio_csv_schema(cur, int(portfolio["id"])) for portfolio in portfolios]
        if request.method == "POST":
            file = request.files.get("portfolio_data_file")
            try:
                portfolio_id = int(request.form.get("portfolio_id", ""))
                if portfolio_id not in {int(portfolio["id"]) for portfolio in portfolios}:
                    raise ValueError("Select an existing portfolio.")
                if not file or not file.filename:
                    raise ValueError("Choose a CSV file.")
                raw = file.stream.read(16 * 1024 * 1024 + 1)
                if len(raw) > 16 * 1024 * 1024:
                    raise ValueError("CSV exceeds the 16 MB limit.")
                text = raw.decode("utf-8-sig")
                cur.execute("SAVEPOINT portfolio_data_csv_import")
                try:
                    summary = import_manual_portfolio_csv(cur, portfolio_id, text)
                    cur.execute("RELEASE SAVEPOINT portfolio_data_csv_import")
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT portfolio_data_csv_import")
                    cur.execute("RELEASE SAVEPOINT portfolio_data_csv_import")
                    raise
                flash(
                    f"Imported {summary.dates_imported} dates from {summary.start_date} to {summary.end_date}: "
                    f"{summary.prices_imported} prices and {summary.cash_balances_imported} cash balances.",
                    "ok",
                )
                return redirect(url_for("admin.portfolio_data_import"))
            except Exception as exc:
                flash(f"Portfolio data import failed: {exc}", "error")
        return render_template("admin_portfolio_data_import.html", portfolios=portfolios, schemas=schemas)


@bp.route("/portfolio-data/template/<int:portfolio_id>")
@admin_required
def portfolio_data_template(portfolio_id: int):
    with get_db_cursor() as (_, cur):
        schema = portfolio_csv_schema(cur, portfolio_id)
    content = (schema.header + "\n").encode("utf-8")
    return send_file(
        io.BytesIO(content),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"manual_data_template_{_safe_filename(schema.portfolio_name)}.csv",
    )


@bp.route("/portfolio-data/audit", methods=["GET", "POST"])
@admin_required
def portfolio_price_audit():
    with get_db_cursor() as (_, cur):
        portfolios = _all_portfolios(cur)
    if request.method == "POST":
        try:
            portfolio_id = int(request.form.get("portfolio_id", ""))
            if portfolio_id not in {int(portfolio["id"]) for portfolio in portfolios}:
                raise ValueError("Select an existing portfolio.")
            start_date = date.fromisoformat(request.form.get("start_date", ""))
            end_date = date.fromisoformat(request.form.get("end_date", ""))
            history = get_portfolio_audit_price_history(portfolio_id, start_date, end_date)
            if history.empty:
                raise ValueError("No security, benchmark, or cash observations exist for that range.")
            portfolio_name = next(
                str(portfolio["portfolio_name"])
                for portfolio in portfolios
                if int(portfolio["id"]) == portfolio_id
            )
            content = history.to_csv(date_format="%Y-%m-%d").encode("utf-8")
            return send_file(
                io.BytesIO(content),
                mimetype="text/csv",
                as_attachment=True,
                download_name=(
                    f"prices_{_safe_filename(portfolio_name)}_"
                    f"{start_date.isoformat()}_{end_date.isoformat()}.csv"
                ),
            )
        except Exception as exc:
            flash(f"Price audit export failed: {exc}", "error")
    return render_template("admin_portfolio_price_audit.html", portfolios=portfolios)


@bp.route("/allocations/import", methods=["GET", "POST"])
@admin_required
def allocations_import():
    expected = ["portfolio_name", "security_code", "effective_from", "target_capital"]
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        if request.method == "POST":
            file = request.files.get("allocations_file")
            if not file or not file.filename:
                flash("Choose a CSV file.", "error")
                return render_template("admin_allocations_import.html")
            try:
                reader = csv.DictReader(io.StringIO(file.stream.read(16 * 1024 * 1024 + 1).decode("utf-8-sig")))
                if reader.fieldnames != expected:
                    raise ValueError("Headers must be exactly: " + ",".join(expected))
                cur.execute("SELECT id,portfolio_name FROM portfolios")
                portfolios = {r["portfolio_name"]: int(r["id"]) for r in cur.fetchall()}
                cur.execute("SELECT id,code FROM securities")
                securities = {r["code"].upper(): int(r["id"]) for r in cur.fetchall()}
                count = 0
                for idx, row in enumerate(reader, start=2):
                    name = str(row["portfolio_name"] or "").strip()
                    code = str(row["security_code"] or "").strip().upper()
                    if name not in portfolios:
                        raise ValueError(f"Row {idx}: unknown portfolio_name.")
                    effective_from = date.fromisoformat(str(row["effective_from"]).strip())
                    target_capital = float(row["target_capital"])
                    if not math.isfinite(target_capital) or target_capital < 0:
                        raise ValueError(f"Row {idx}: target_capital must be a non-negative finite number.")
                    if code == "LIQUIDITY":
                        cur.execute(
                            """INSERT INTO portfolio_liquidity_allocations(portfolio_id,effective_from,target_capital)
                               VALUES (%s,%s,%s)
                               ON CONFLICT (portfolio_id,effective_from) DO UPDATE SET target_capital=EXCLUDED.target_capital""",
                            (portfolios[name], effective_from, target_capital),
                        )
                    elif code in securities:
                        portfolio_security_id = _portfolio_security_id(cur, portfolios[name], securities[code])
                        cur.execute(
                            """INSERT INTO portfolio_security_parameters(portfolio_security_id,parameter_code,effective_from,numeric_value)
                               VALUES (%s,'TARGET_CAPITAL',%s,%s)
                               ON CONFLICT (portfolio_security_id,parameter_code,effective_from)
                               DO UPDATE SET numeric_value=EXCLUDED.numeric_value""",
                            (portfolio_security_id, effective_from, target_capital),
                        )
                    else:
                        raise ValueError(f"Row {idx}: unknown security_code (use LIQUIDITY for portfolio cash).")
                    count += 1
                if not count:
                    raise ValueError("CSV contains no data rows.")
                flash(f"Imported {count} target-capital allocation rows.", "ok")
                return redirect(url_for("admin.allocations_import"))
            except Exception as exc:
                flash(f"Allocation import failed: {exc}", "error")
    return render_template("admin_allocations_import.html")


@bp.route("/market-data/import", methods=["GET", "POST"])
@admin_required
def market_data_import():
    expected = ["kind", "code", "date", "value"]
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        if request.method == "POST":
            file = request.files.get("market_data_file")
            if not file or not file.filename:
                flash("Choose a CSV file.", "error")
                return render_template("admin_market_data_import.html")
            try:
                text = file.stream.read(16 * 1024 * 1024 + 1).decode("utf-8-sig")
                if len(text.encode("utf-8")) > 16 * 1024 * 1024:
                    raise ValueError("CSV exceeds the 16 MB limit.")
                reader = csv.DictReader(io.StringIO(text))
                if reader.fieldnames != expected:
                    raise ValueError("Headers must be exactly: " + ",".join(expected))
                cur.execute("SELECT id, name FROM currencies")
                currencies = {str(r["name"]): int(r["id"]) for r in cur.fetchall()}
                risk_free_rates = []
                for idx, row in enumerate(reader, start=2):
                    kind = str(row["kind"] or "").strip().lower()
                    code = str(row["code"] or "").strip().upper()
                    try:
                        observation_date = date.fromisoformat(str(row["date"]).strip())
                        value = float(row["value"])
                        if not math.isfinite(value):
                            raise ValueError("value must be finite")
                        if kind == "risk_free_rate":
                            if code not in currencies or not -1 <= value <= 1:
                                raise ValueError("unknown currency code or rate outside -100% to 100%")
                            risk_free_rates.append((currencies[code], observation_date, value))
                        else:
                            raise ValueError("kind must be risk_free_rate. Use Portfolio price import for prices and cash.")
                    except Exception as exc:
                        raise ValueError(f"Row {idx}: {exc}") from exc
                if not risk_free_rates:
                    raise ValueError("CSV contains no data rows.")
                cur.execute("SAVEPOINT market_data_csv_import")
                try:
                    for currency_id, observation_date, value in risk_free_rates:
                        cur.execute(
                            """INSERT INTO currency_parameter_values(currency_id,parameter_code,effective_from,value_numeric)
                               VALUES (%s,'RISK_FREE_RATE',%s,%s)
                               ON CONFLICT (currency_id,parameter_code,effective_from)
                               DO UPDATE SET value_numeric=EXCLUDED.value_numeric""",
                            (currency_id, observation_date, value),
                        )
                    cur.execute("RELEASE SAVEPOINT market_data_csv_import")
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT market_data_csv_import")
                    cur.execute("RELEASE SAVEPOINT market_data_csv_import")
                    raise
                flash(
                    f"Imported {len(risk_free_rates)} risk-free rates.",
                    "ok",
                )
                return redirect(url_for("admin.market_data_import"))
            except Exception as exc:
                flash(f"Market data import failed: {exc}", "error")
    return render_template("admin_market_data_import.html")


@bp.route("/security-terms", methods=["GET", "POST"])
@admin_required
def security_terms():
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        cur.execute("SELECT id, code FROM securities ORDER BY code")
        securities = cur.fetchall()
        row = {"effective_from": date.today().isoformat(),
               "manager_performance_fee": 0, "amc_performance_fee": 0, "amc_management_fee": 0,
               "apply_fee_waterfall": False}
        portfolio_id = request.form.get("portfolio_id", request.args.get("portfolio_id", ""))
        security_id = request.form.get("security_id", request.args.get("security_id", ""))
        if portfolio_id and security_id:
            relationship_id = _portfolio_security_id(cur, int(portfolio_id), int(security_id))
            cur.execute(
                """SELECT
                     COALESCE((SELECT fee_value FROM portfolio_security_fee_rates WHERE portfolio_security_id=%s AND fee_type='MANAGER_PERFORMANCE' AND effective_from<=CURRENT_DATE ORDER BY effective_from DESC LIMIT 1),0) manager_performance_fee,
                     COALESCE((SELECT fee_value FROM portfolio_security_fee_rates WHERE portfolio_security_id=%s AND fee_type='AMC_PERFORMANCE' AND effective_from<=CURRENT_DATE ORDER BY effective_from DESC LIMIT 1),0) amc_performance_fee,
                     COALESCE((SELECT fee_value FROM portfolio_security_fee_rates WHERE portfolio_security_id=%s AND fee_type='AMC_MANAGEMENT' AND effective_from<=CURRENT_DATE ORDER BY effective_from DESC LIMIT 1),0) amc_management_fee,
                     COALESCE((SELECT boolean_value FROM portfolio_security_parameters WHERE portfolio_security_id=%s AND parameter_code='WATERFALL_ENABLED' AND effective_from<=CURRENT_DATE ORDER BY effective_from DESC LIMIT 1),FALSE) apply_fee_waterfall""",
                (relationship_id, relationship_id, relationship_id, relationship_id),
            )
            current = cur.fetchone()
            if current:
                row.update(current)
                row["effective_from"] = date.today().isoformat()
        if request.method == "POST":
            try:
                portfolio_id = int(portfolio_id)
                security_id = int(security_id)
                effective_from = date.fromisoformat(request.form.get("effective_from", ""))
                manager_fee = float(request.form.get("manager_performance_fee", "0"))
                amc_perf_fee = float(request.form.get("amc_performance_fee", "0"))
                amc_mgmt_fee = float(request.form.get("amc_management_fee", "0"))
                apply_fee_waterfall = request.form.get("apply_fee_waterfall") == "1"
                if any(not 0 <= f <= 1 for f in (manager_fee, amc_perf_fee, amc_mgmt_fee)):
                    raise ValueError("Fee rates must be between 0 and 1.")
                relationship_id = _portfolio_security_id(cur, portfolio_id, security_id)
                for fee_type, fee_value in (("MANAGER_PERFORMANCE", manager_fee), ("AMC_PERFORMANCE", amc_perf_fee), ("AMC_MANAGEMENT", amc_mgmt_fee)):
                    cur.execute("""INSERT INTO portfolio_security_fee_rates(portfolio_security_id,fee_type,fee_value,effective_from)
                                   VALUES (%s,%s,%s,%s) ON CONFLICT (portfolio_security_id,fee_type,effective_from)
                                   DO UPDATE SET fee_value=EXCLUDED.fee_value""", (relationship_id, fee_type, fee_value, effective_from))
                cur.execute("""INSERT INTO portfolio_security_parameters(portfolio_security_id,parameter_code,effective_from,boolean_value)
                               VALUES (%s,'WATERFALL_ENABLED',%s,%s)
                               ON CONFLICT (portfolio_security_id,parameter_code,effective_from)
                               DO UPDATE SET boolean_value=EXCLUDED.boolean_value""", (relationship_id, effective_from, apply_fee_waterfall))
                flash("Security terms saved with the selected effective date.", "ok")
                return redirect(url_for("admin.security_terms", portfolio_id=portfolio_id, security_id=security_id))
            except Exception as exc:
                flash(f"Could not save security terms: {exc}", "error")
    return render_template("admin_security_terms.html", portfolios=portfolios, securities=securities,
                           row=row, selected_portfolio_id=portfolio_id, selected_security_id=security_id)


@bp.route("/nav-data")
@admin_required
def nav_data():
    with get_db_cursor() as (_, cur):
        cur.execute(
            """
            SELECT n.*, p.portfolio_name
            FROM portfolio_data_nav_date n
            JOIN portfolios p ON p.id = n.portfolio_id
            ORDER BY n.nav_date DESC, n.id DESC
            """
        )
        rows = cur.fetchall()
    return render_template("admin_nav_data.html", rows=rows)


@bp.route("/nav-data/new", methods=["GET", "POST"])
@admin_required
def nav_data_new():
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        if request.method == "POST":
            cur.execute(
                """
                INSERT INTO portfolio_data_nav_date(portfolio_id, nav_date, total_assets_euros_pc, liabilities_pc)
                VALUES (%s, %s, %s, %s)
                """,
                _nav_data_form_values(),
            )
            flash("NAV row created.", "ok")
            return redirect(url_for("admin.nav_data"))

    return render_template("admin_nav_data_form.html", mode="new", row=None, portfolios=portfolios)


@bp.route("/nav-data/<int:row_id>/edit", methods=["GET", "POST"])
@admin_required
def nav_data_edit(row_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        cur.execute("SELECT * FROM portfolio_data_nav_date WHERE id = %s", (row_id,))
        row = cur.fetchone()
        if not row:
            flash("NAV row not found.", "error")
            return redirect(url_for("admin.nav_data"))

        if request.method == "POST":
            cur.execute(
                """
                UPDATE portfolio_data_nav_date
                SET portfolio_id=%s, nav_date=%s, total_assets_euros_pc=%s, liabilities_pc=%s
                WHERE id=%s
                """,
                (*_nav_data_form_values(), row_id),
            )
            flash("NAV row updated.", "ok")
            return redirect(url_for("admin.nav_data"))

    return render_template("admin_nav_data_form.html", mode="edit", row=row, portfolios=portfolios)


@bp.route("/nav-data/<int:row_id>/delete", methods=["GET", "POST"])
@admin_required
def nav_data_delete(row_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        row, response = _fetch_row_or_redirect(
            cur,
            """
            SELECT n.id, n.nav_date, p.portfolio_name
            FROM portfolio_data_nav_date n
            JOIN portfolios p ON p.id = n.portfolio_id
            WHERE n.id = %s
            """,
            (row_id,),
            "NAV row not found.",
            "admin.nav_data",
        )
        if response:
            return response

        if request.method == "POST":
            return _execute_delete_and_redirect(
                cur,
                "DELETE FROM portfolio_data_nav_date WHERE id = %s",
                (row_id,),
                "NAV row deleted.",
                "admin.nav_data",
                blocked_message="NAV row cannot be deleted because it is referenced by other records.",
            )

    label = f"{row['portfolio_name']} / {row['nav_date']}"
    return render_template("admin_confirm_delete.html", title="Delete NAV Row", object_name=label)


@bp.route("/valuation-inputs")
@admin_required
def valuation_inputs():
    with get_db_cursor() as (_, cur):
        cur.execute(
            """
            SELECT v.id, v.portfolio_id, p.portfolio_name, v.valuation_date, v.unrealised_results_pc
            FROM portfolio_data_valuation_date v
            JOIN portfolios p ON p.id = v.portfolio_id
            ORDER BY v.valuation_date DESC, v.id DESC
            """
        )
        rows = cur.fetchall()
    return render_template("admin_valuation_inputs.html", rows=rows)


@bp.route("/valuation-inputs/new", methods=["GET", "POST"])
@admin_required
def valuation_inputs_new():
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        if request.method == "POST":
            cur.execute(
                """
                INSERT INTO portfolio_data_valuation_date(portfolio_id, valuation_date, unrealised_results_pc)
                VALUES (%s, %s, %s)
                """,
                _valuation_input_form_values(),
            )
            flash("Valuation input row created.", "ok")
            return redirect(url_for("admin.valuation_inputs"))

    return render_template("admin_valuation_inputs_form.html", mode="new", row=None, portfolios=portfolios)


@bp.route("/valuation-inputs/<int:row_id>/edit", methods=["GET", "POST"])
@admin_required
def valuation_inputs_edit(row_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        portfolios = _all_portfolios(cur)
        cur.execute("SELECT * FROM portfolio_data_valuation_date WHERE id = %s", (row_id,))
        row = cur.fetchone()
        if not row:
            flash("Valuation input row not found.", "error")
            return redirect(url_for("admin.valuation_inputs"))

        if request.method == "POST":
            cur.execute(
                """
                UPDATE portfolio_data_valuation_date
                SET portfolio_id=%s, valuation_date=%s, unrealised_results_pc=%s
                WHERE id=%s
                """,
                (*_valuation_input_form_values(), row_id),
            )
            flash("Valuation input row updated.", "ok")
            return redirect(url_for("admin.valuation_inputs"))

    return render_template("admin_valuation_inputs_form.html", mode="edit", row=row, portfolios=portfolios)


@bp.route("/valuation-inputs/<int:row_id>/delete", methods=["GET", "POST"])
@admin_required
def valuation_inputs_delete(row_id: int):
    with get_db_cursor(commit=request.method == "POST") as (_, cur):
        row, response = _fetch_row_or_redirect(
            cur,
            """
            SELECT v.id, v.valuation_date, p.portfolio_name
            FROM portfolio_data_valuation_date v
            JOIN portfolios p ON p.id = v.portfolio_id
            WHERE v.id = %s
            """,
            (row_id,),
            "Valuation input row not found.",
            "admin.valuation_inputs",
        )
        if response:
            return response

        if request.method == "POST":
            return _execute_delete_and_redirect(
                cur,
                "DELETE FROM portfolio_data_valuation_date WHERE id = %s",
                (row_id,),
                "Valuation input row deleted.",
                "admin.valuation_inputs",
                blocked_message="Valuation input row cannot be deleted because it is referenced by other records.",
            )

    label = f"{row['portfolio_name']} / {row['valuation_date']}"
    return render_template("admin_confirm_delete.html", title="Delete Valuation Row", object_name=label)
