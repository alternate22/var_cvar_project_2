"""Shared PostgreSQL access for the application; defaults to ``var_cvar_2``."""

import os
import logging
from datetime import date
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import numpy as np
import pandas as pd

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:  # pragma: no cover - environment dependent
    psycopg2 = None


logger = logging.getLogger(__name__)

_selected_portfolio_id: ContextVar[int | None] = ContextVar(
    "selected_portfolio_id", default=None)
_selected_valuation_date: ContextVar[date | None] = ContextVar(
    "selected_valuation_date", default=None)


@contextmanager
def selection_scope(portfolio_id: int | None = None, valuation_date: date | None = None):
    token_portfolio = _selected_portfolio_id.set(portfolio_id)
    token_valuation = _selected_valuation_date.set(valuation_date)
    try:
        yield
    finally:
        _selected_portfolio_id.reset(token_portfolio)
        _selected_valuation_date.reset(token_valuation)


def get_connection():
    if psycopg2 is None:
        raise RuntimeError(
            "psycopg2 is required. Install it with 'pip install psycopg2-binary'."
        )
    dsn = os.getenv("DATABASE_URL")

    kwargs = {"cursor_factory": RealDictCursor}
    if dsn:
        return psycopg2.connect(dsn, **kwargs)

    connect_kwargs = {
        "dbname": os.getenv("PGDATABASE", "var_cvar_2"),
        "user": os.getenv("PGUSER", os.getenv("USER", "jlv")),
        "host": os.getenv("PGHOST", "localhost"),
        "port": os.getenv("PGPORT", "5432"),
        **kwargs
    }
    password = os.getenv("PGPASSWORD")
    if password:
        connect_kwargs["password"] = password
    return psycopg2.connect(**connect_kwargs)


def _as_date(value: Any) -> date:
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, date):
        return value
    return pd.to_datetime(value).date()


def _fetch_one(cur, query: str, params=()):
    cur.execute(query, params)
    return cur.fetchone()


def _fetch_all(cur, query: str, params=()):
    cur.execute(query, params)
    return cur.fetchall()


def _value(row: dict[str, Any], *keys: str, default: float = 0.0) -> float:
    return next((float(row[k]) for k in keys if row.get(k) is not None), float(default))


def _currency_display(base_currency: str) -> str:
    # Keep EUR rendering identical to legacy report, use ISO code for others.
    if base_currency.upper() == "EUR":
        return "€"
    return base_currency.upper()


def get_active_portfolio(cur):
    selected_portfolio_id = _selected_portfolio_id.get()
    selected_valuation_date = _selected_valuation_date.get()
    params_date = selected_valuation_date
    if selected_portfolio_id is not None:
        row = _fetch_one(
            cur,
            """
            SELECT p.*, COALESCE(f.management_fee,0) management_fee, COALESCE(f.administration_fee,0) administration_fee,
                   COALESCE(sp.number_of_days,0) number_of_days, COALESCE(sp.rows_to_keep,0) rows_to_keep,
                   COALESCE(sp.confidence_level,.99) confidence_level, COALESCE(sp.trading_days_per_year,252) trading_days_per_year,
                   COALESCE(sp.window_6m_observations,126) window_6m_observations, COALESCE(sp.window_1y_observations,252) window_1y_observations,
                   COALESCE(sp.window_2y_observations,504) window_2y_observations
            FROM portfolios p
            LEFT JOIN LATERAL (
                SELECT MAX(fee_value) FILTER (WHERE fee_type='MANAGEMENT') management_fee, MAX(fee_value) FILTER (WHERE fee_type='ADMINISTRATION') administration_fee
                FROM (SELECT DISTINCT ON (fee_type) fee_type,fee_value FROM portfolio_fee_rates WHERE portfolio_id=p.id AND effective_from<=COALESCE(%s,(SELECT MAX(valuation_date) FROM portfolio_data_valuation_date WHERE portfolio_id=p.id),CURRENT_DATE) ORDER BY fee_type,effective_from DESC) x
            ) f ON TRUE
            LEFT JOIN LATERAL (
                SELECT MAX(value_numeric) FILTER (WHERE parameter_code='NUMBER_OF_DAYS') number_of_days, MAX(value_numeric) FILTER (WHERE parameter_code='ROWS_TO_KEEP') rows_to_keep, MAX(value_numeric) FILTER (WHERE parameter_code='CONFIDENCE_LEVEL') confidence_level, MAX(value_numeric) FILTER (WHERE parameter_code='TRADING_DAYS_PER_YEAR') trading_days_per_year, MAX(value_numeric) FILTER (WHERE parameter_code='WINDOW_6M_OBSERVATIONS') window_6m_observations, MAX(value_numeric) FILTER (WHERE parameter_code='WINDOW_1Y_OBSERVATIONS') window_1y_observations, MAX(value_numeric) FILTER (WHERE parameter_code='WINDOW_2Y_OBSERVATIONS') window_2y_observations
                FROM (SELECT DISTINCT ON (parameter_code) parameter_code,value_numeric FROM system_parameter_values WHERE effective_from<=COALESCE(%s,(SELECT MAX(valuation_date) FROM portfolio_data_valuation_date WHERE portfolio_id=p.id),CURRENT_DATE) ORDER BY parameter_code,effective_from DESC) x
            ) sp ON TRUE
            WHERE p.id = %s LIMIT 1
            """,
            (params_date, params_date, int(selected_portfolio_id)),
        )
    else:
        row = _fetch_one(
            cur,
            """
            SELECT p.*, COALESCE(f.management_fee,0) management_fee, COALESCE(f.administration_fee,0) administration_fee,
                   COALESCE(sp.number_of_days,0) number_of_days, COALESCE(sp.rows_to_keep,0) rows_to_keep,
                   COALESCE(sp.confidence_level,.99) confidence_level, COALESCE(sp.trading_days_per_year,252) trading_days_per_year,
                   COALESCE(sp.window_6m_observations,126) window_6m_observations, COALESCE(sp.window_1y_observations,252) window_1y_observations, COALESCE(sp.window_2y_observations,504) window_2y_observations
            FROM portfolios p
            LEFT JOIN LATERAL (
                SELECT MAX(fee_value) FILTER (WHERE fee_type='MANAGEMENT') management_fee, MAX(fee_value) FILTER (WHERE fee_type='ADMINISTRATION') administration_fee
                FROM (SELECT DISTINCT ON (fee_type) fee_type,fee_value FROM portfolio_fee_rates WHERE portfolio_id=p.id AND effective_from<=COALESCE((SELECT MAX(valuation_date) FROM portfolio_data_valuation_date WHERE portfolio_id=p.id),CURRENT_DATE) ORDER BY fee_type,effective_from DESC) x
            ) f ON TRUE
            LEFT JOIN LATERAL (
                SELECT MAX(value_numeric) FILTER (WHERE parameter_code='NUMBER_OF_DAYS') number_of_days, MAX(value_numeric) FILTER (WHERE parameter_code='ROWS_TO_KEEP') rows_to_keep, MAX(value_numeric) FILTER (WHERE parameter_code='CONFIDENCE_LEVEL') confidence_level, MAX(value_numeric) FILTER (WHERE parameter_code='TRADING_DAYS_PER_YEAR') trading_days_per_year, MAX(value_numeric) FILTER (WHERE parameter_code='WINDOW_6M_OBSERVATIONS') window_6m_observations, MAX(value_numeric) FILTER (WHERE parameter_code='WINDOW_1Y_OBSERVATIONS') window_1y_observations, MAX(value_numeric) FILTER (WHERE parameter_code='WINDOW_2Y_OBSERVATIONS') window_2y_observations
                FROM (SELECT DISTINCT ON (parameter_code) parameter_code,value_numeric FROM system_parameter_values WHERE effective_from<=COALESCE((SELECT MAX(valuation_date) FROM portfolio_data_valuation_date WHERE portfolio_id=p.id),CURRENT_DATE) ORDER BY parameter_code,effective_from DESC) x
            ) sp ON TRUE
            ORDER BY p.id LIMIT 1
            """,
        )
    if not row:
        raise RuntimeError("No portfolio found in table 'portfolios'.")
    return row


def _portfolio_priced_securities(
    cur, portfolio_id: int, valuation_date: date, include_benchmark: bool = False
) -> list[dict[str, Any]]:
    """Return the valuation-date holdings, followed by the effective benchmark."""
    cur.execute(
        """SELECT s.id AS security_id,s.code
           FROM portfolio_positions pp
           JOIN portfolio_securities ps ON ps.id=pp.portfolio_security_id
           JOIN securities s ON s.id=ps.security_id
           WHERE ps.portfolio_id=%s AND pp.effective_from=%s
           ORDER BY pp.id""",
        (int(portfolio_id), valuation_date),
    )
    sources = list(cur.fetchall())
    if include_benchmark:
        cur.execute(
            """SELECT s.id AS security_id,s.code
               FROM portfolio_benchmarks pb JOIN securities s ON s.id=pb.security_id
               WHERE pb.portfolio_id=%s AND pb.effective_from<=%s
               ORDER BY pb.effective_from DESC LIMIT 1""",
            (int(portfolio_id), valuation_date),
        )
        benchmark = cur.fetchone()
        if benchmark:
            sources.append(benchmark)

    unique_sources: list[dict[str, Any]] = []
    seen_security_ids: set[int] = set()
    for source in sources:
        security_id = int(source["security_id"])
        if security_id not in seen_security_ids:
            unique_sources.append(source)
            seen_security_ids.add(security_id)
    return unique_sources


def get_portfolio_price_history(
    portfolio_id: int,
    valuation_date: date,
    *,
    start_date: date | None = None,
    include_benchmark: bool = False,
) -> pd.DataFrame:
    """Read the selected portfolio's market prices directly from PostgreSQL.

    The returned frame is the in-memory input for analytics.  Both manually
    imported prices and Yahoo-updated prices live in the same ``prices`` table.
    """
    with get_connection() as conn, conn.cursor() as cur:
        sources = _portfolio_priced_securities(
            cur, portfolio_id, valuation_date, include_benchmark=include_benchmark
        )
        if not sources:
            return pd.DataFrame()
        security_ids = [int(source["security_id"]) for source in sources]
        cur.execute(
            """SELECT p.date,s.id AS security_id,s.code,p.closing_price
               FROM prices p JOIN securities s ON s.id=p.security_id
               WHERE p.security_id=ANY(%s) AND p.date<=%s
                 AND (%s::date IS NULL OR p.date>=%s::date)
               ORDER BY p.date,s.code""",
            (security_ids, valuation_date, start_date, start_date),
        )
        rows = cur.fetchall()

    codes = [str(source["code"]) for source in sources]
    if rows:
        history = pd.DataFrame.from_records(rows).pivot(
            index="date", columns="code", values="closing_price"
        )
        history.index = pd.to_datetime(history.index)
    else:
        history = pd.DataFrame(index=pd.DatetimeIndex([], name="Date"))
    history = history.reindex(columns=codes).sort_index()
    history.index.name = "Date"
    return history


def get_portfolio_audit_price_history(
    portfolio_id: int, start_date: date, end_date: date
) -> pd.DataFrame:
    """Return dated holdings, benchmark, and effective cash for audit export."""
    if start_date > end_date:
        raise ValueError("Start date must be on or before end date.")

    prices = get_portfolio_price_history(
        portfolio_id,
        end_date,
        start_date=start_date,
        include_benchmark=True,
    )
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT date,amount FROM portfolio_cash_balances
               WHERE portfolio_id=%s AND date<=%s ORDER BY date""",
            (int(portfolio_id), end_date),
        )
        cash_rows = cur.fetchall()

    cash_dates = [pd.Timestamp(row["date"]) for row in cash_rows if row["date"] >= start_date]
    audit_index = pd.DatetimeIndex(sorted(set(prices.index).union(cash_dates)), name="Date")
    audit = prices.reindex(audit_index)
    if cash_rows:
        cash = pd.Series(
            [float(row["amount"]) for row in cash_rows],
            index=pd.DatetimeIndex([pd.Timestamp(row["date"]) for row in cash_rows]),
            dtype=float,
        )
        effective_cash = cash.reindex(cash.index.union(audit_index)).sort_index().ffill().reindex(audit_index)
    else:
        effective_cash = pd.Series(0.0, index=audit_index)
    audit.insert(0, "cash", effective_cash.fillna(0.0))
    audit.index.name = "date"
    return audit


def _get_portfolio_base_currency(cur, portfolio: dict[str, Any]) -> str:
    currency_id = portfolio.get("currency_id")
    if currency_id is None:
        # Backward-compatible fallback if schema has not been migrated yet.
        return "EUR"
    row = _fetch_one(
        cur, "SELECT name FROM currencies WHERE id = %s", (int(currency_id),))
    if not row:
        raise RuntimeError(
            f"Portfolio base currency_id {currency_id} not found in currencies.")
    return str(row["name"])


def get_latest_valuation_row(cur, portfolio_id: int):
    selected_valuation_date = _selected_valuation_date.get()
    if selected_valuation_date is not None:
        row = _fetch_one(
            cur,
            """
            SELECT *
            FROM portfolio_data_valuation_date
            WHERE portfolio_id = %s AND valuation_date = %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (portfolio_id, selected_valuation_date),
        )
    else:
        row = _fetch_one(
            cur,
            """
            SELECT *
            FROM portfolio_data_valuation_date
            WHERE portfolio_id = %s
            ORDER BY valuation_date DESC
            LIMIT 1
            """,
            (portfolio_id,),
        )
    if not row:
        raise RuntimeError(
            "No data found in 'portfolio_data_valuation_date' for the active portfolio."
        )
    return row


def get_nav_row(cur, portfolio_id: int, valuation_date: date):
    row = _fetch_one(
        cur,
        """
        SELECT *
        FROM portfolio_data_nav_date
        WHERE portfolio_id = %s AND nav_date <= %s
        ORDER BY nav_date DESC
        LIMIT 1
        """,
        (portfolio_id, valuation_date),
    )
    if row:
        return row

    row = _fetch_one(
        cur,
        """
        SELECT *
        FROM portfolio_data_nav_date
        WHERE portfolio_id = %s
        ORDER BY nav_date DESC
        LIMIT 1
        """,
        (portfolio_id,),
    )
    if not row:
        raise RuntimeError(
            "No data found in 'portfolio_data_nav_date' for the active portfolio.")
    return row


def _lookup_latest_prices(cur, valuation_date: date):
    rows = _fetch_all(
        cur,
        """
        SELECT DISTINCT ON (s.code)
            s.code,
            p.closing_price,
            p.date
        FROM prices p
        JOIN securities s ON s.id = p.security_id
        WHERE p.date <= %s
        ORDER BY s.code, p.date DESC
        """,
        (valuation_date,),
    )
    return {row["code"]: float(row["closing_price"]) for row in rows}


def _positions_snapshot(cur, portfolio_id: int, valuation_date: date):
    rows = _fetch_all(
        cur,
        """
        SELECT
            pp.id AS portfolio_position_id,
            pp.nbr_lots,
            pp.long_short,
            s.id AS security_id,
            s.code,
            s.asset_class,
            s.price_source,
            s.provider_symbol,
            COALESCE(sp.manager_performance_fee, 0) AS manager_performance_fee,
            COALESCE(sp.amc_performance_fee, 0) AS amc_performance_fee,
            COALESCE(sp.amc_management_fee, 0) AS amc_management_fee,
            COALESCE((SELECT boolean_value FROM portfolio_security_parameters
                      WHERE portfolio_security_id=ps.id
                        AND parameter_code='WATERFALL_ENABLED'
                        AND effective_from<=pp.effective_from
                      ORDER BY effective_from DESC LIMIT 1), FALSE) AS apply_fee_waterfall,
            c.name AS security_currency
        FROM portfolio_positions pp
        JOIN portfolio_securities ps ON ps.id=pp.portfolio_security_id
        JOIN securities s ON s.id = ps.security_id
        LEFT JOIN LATERAL (
            SELECT MAX(fee_value) FILTER (WHERE fee_type='MANAGER_PERFORMANCE') AS manager_performance_fee,
                   MAX(fee_value) FILTER (WHERE fee_type='AMC_PERFORMANCE') AS amc_performance_fee,
                   MAX(fee_value) FILTER (WHERE fee_type='AMC_MANAGEMENT') AS amc_management_fee
            FROM (SELECT DISTINCT ON (fee_type) fee_type,fee_value FROM portfolio_security_fee_rates
                  WHERE portfolio_security_id=ps.id AND effective_from<=pp.effective_from
                  ORDER BY fee_type,effective_from DESC) x
        ) sp ON TRUE
        LEFT JOIN currencies c ON c.id = s.currency_id
        WHERE ps.portfolio_id = %s AND pp.effective_from = %s
        ORDER BY pp.id
        """,
        (portfolio_id, valuation_date),
    )
    return rows


def _apply_security_fee_defaults(portfolio, positions, prices_by_code, base_currency):
    total_value = 0.0
    weighted_amc_management_fee = 0.0
    for row in positions:
        code = row["code"]
        price = prices_by_code.get(code)
        if price is None:
            continue
        signed_qty = float(row["nbr_lots"])
        exposure = abs(signed_qty * float(price))
        total_value += exposure
        weighted_amc_management_fee += exposure * float(row.get("amc_management_fee") or 0)
    if not float(portfolio.get("management_fee") or 0) and total_value:
        portfolio["management_fee"] = weighted_amc_management_fee / total_value


def _with_valuation(cur):
    portfolio = get_active_portfolio(cur)
    valuation = get_latest_valuation_row(cur, portfolio["id"])
    valuation_date = _as_date(valuation["valuation_date"])
    cur.execute(
        "SELECT amount FROM portfolio_cash_balances WHERE portfolio_id=%s AND date<=%s ORDER BY date DESC LIMIT 1",
        (int(portfolio["id"]), valuation_date),
    )
    cash_row = cur.fetchone()
    valuation["cash_amount"] = float(cash_row["amount"]) if cash_row else 0.0
    nav = get_nav_row(cur, portfolio["id"], valuation_date)
    return portfolio, valuation, valuation_date, nav


def get_common_variables(script_dir: str, require_prices: bool = True):
    with get_connection() as conn, conn.cursor() as cur:
        portfolio, valuation, valuation_date, nav = _with_valuation(cur)
        base_currency = _get_portfolio_base_currency(cur, portfolio)
        prices_by_code = _lookup_latest_prices(cur, valuation_date)
        positions = _positions_snapshot(cur, portfolio["id"], valuation_date)
        _apply_security_fee_defaults(portfolio, positions, prices_by_code, base_currency)

        if not positions:
            raise RuntimeError(
                "No portfolio positions found for the valuation date.")

        position_values_eur = []
        position_codes = []
        provider_securities = {}

        for row in positions:
            code = row["code"]
            position_codes.append(code)
            if row.get("price_source") != "manual":
                provider_securities[int(row["security_id"])] = {
                    "code": code,
                    "provider_symbol": row.get("provider_symbol") or code,
                }

            # long_short semantics: 1=long, 0=short
            sign = 1.0 if int(row["long_short"]) == 1 else -1.0
            underlying_position_size = float(row["nbr_lots"]) * sign
            if code not in prices_by_code:
                if require_prices:
                    raise RuntimeError(
                        f"Missing price for security '{code}' at or before {valuation_date}.")
                continue

            position_values_eur.append(abs(underlying_position_size * float(prices_by_code[code])))

        cash_value = float(valuation.get("cash_amount") or 0.0)
        total_value_eur = float(sum(position_values_eur) + abs(cash_value))
        priced_positions_count = len(position_values_eur)
        if total_value_eur == 0:
            if require_prices:
                raise RuntimeError(
                    f"Total portfolio position value in {base_currency} is zero. Cannot compute weights."
                )
            weights = np.full((len(position_codes), 1), 1.0 /
                              len(position_codes), dtype=float)
        else:
            weights = np.array(
                [v / total_value_eur for v in position_values_eur], dtype=float).reshape(-1, 1)
            if not require_prices and priced_positions_count != len(position_codes):
                # Import-only callers don't consume weights; keep shape stable regardless.
                weights = np.full((len(position_codes), 1),
                                  1.0 / len(position_codes), dtype=float)

        # A portfolio benchmark is a regular security. Include the currently
        # effective benchmark in provider downloads even when it is not held.
        benchmark = _fetch_one(
            cur,
            """SELECT s.id,s.code,s.price_source,s.provider_symbol
               FROM (
                   SELECT security_id FROM portfolio_benchmarks
                   WHERE portfolio_id=%s AND effective_from<=%s
                   ORDER BY effective_from DESC LIMIT 1
               ) pb JOIN securities s ON s.id=pb.security_id""",
            (int(portfolio["id"]), valuation_date),
        )
        if benchmark and benchmark.get("price_source") != "manual":
            code = str(benchmark["code"])
            provider_securities[int(benchmark["id"])] = {
                "code": code,
                "provider_symbol": benchmark.get("provider_symbol") or code,
            }

        end_date = pd.to_datetime(valuation_date)
        number_of_days = int(portfolio["number_of_days"])
        initial_start = (end_date - pd.Timedelta(days=number_of_days)).date()
        provider_price_requests = {}
        for security_id, provider in provider_securities.items():
            code = provider["code"]
            latest = _fetch_one(
                cur,
                "SELECT MAX(date) AS latest_date FROM prices WHERE security_id=%s AND date<=%s",
                (security_id, valuation_date),
            )
            # Start on the latest stored date (inclusive) to refresh that
            # observation and then append all new dates through the request.
            provider_price_requests[code] = {
                "security_id": security_id,
                "provider_symbol": provider["provider_symbol"],
                "start_date": latest["latest_date"] or initial_start,
            }

        return {
            "provider_price_requests": provider_price_requests,
            "end_date": end_date,
            "start_date": end_date - pd.Timedelta(days=number_of_days),
            # Preserve portfolio position order for the consolidated price frame.
            "script_dir": script_dir,
            "weights": weights,
            "position_codes": position_codes,
            "benchmark_code": str(benchmark["code"]) if benchmark else None,
            "confidence_level": float(portfolio["confidence_level"]),
            "trading_days_per_year": int(portfolio["trading_days_per_year"]),
            "window_6m_observations": int(portfolio["window_6m_observations"]),
            "window_1y_observations": int(portfolio["window_1y_observations"]),
            "window_2y_observations": int(portfolio["window_2y_observations"]),
            "number_of_days": number_of_days,
            "rows_to_keep": int(portfolio["rows_to_keep"]),
            "portfolio_id": int(portfolio["id"]),
            "portfolio_name": str(portfolio["portfolio_name"]),
            "valuation_date": valuation_date,
            "base_currency": base_currency,
            "nav_date": _as_date(nav["nav_date"]),
            "last_nav_total_assets_euros": _value(nav, "total_assets_euros_pc", "total_assets_euros"),
            "liabilities_last_nav_euros": _value(nav, "liabilities_pc", "liabilities_euros"),
            "valuation_date_cash_euros": float(valuation.get("cash_amount") or 0.0),
            "valuation_date_unrealised_results": _value(
                valuation, "unrealised_results_pc", "valuation_date_unrealised_results"
            ),
        }


def write_price_history(prices_df: pd.DataFrame) -> int:
    """Upsert every dated security observation in a price-history frame."""
    if prices_df.empty:
        return 0
    frame = prices_df.copy()
    frame.index = pd.to_datetime(frame.index).date
    written = 0
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT id,upper(code) AS code FROM securities")
        security_ids = {row["code"]: int(row["id"]) for row in cur.fetchall()}
        for observation_date, values in frame.iterrows():
            for raw_code, raw_price in values.items():
                if pd.isna(raw_price):
                    continue
                code = str(raw_code).upper()
                security_id = security_ids.get(code)
                if security_id is None:
                    logger.warning("Skipping price for unknown security code '%s'.", raw_code)
                    continue
                price = float(raw_price)
                if not np.isfinite(price) or price <= 0:
                    raise ValueError(f"Price for {raw_code} on {observation_date} must be positive and finite.")
                cur.execute(
                    """INSERT INTO prices(security_id,date,closing_price)
                       VALUES (%s,%s,%s)
                       ON CONFLICT (security_id,date) DO UPDATE SET
                         closing_price=EXCLUDED.closing_price""",
                    (security_id, observation_date, price),
                )
                written += 1
        conn.commit()
    return written


def get_price_history(codes: list[str], start_date: date, end_date: date) -> pd.DataFrame:
    """Read shared price history for the requested security codes and date range."""
    normalized_codes = list(dict.fromkeys(str(code).upper() for code in codes))
    if not normalized_codes:
        return pd.DataFrame()
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT p.date,s.code,p.closing_price
               FROM prices p JOIN securities s ON s.id=p.security_id
               WHERE upper(s.code)=ANY(%s) AND p.date BETWEEN %s AND %s
               ORDER BY p.date,s.code""",
            (normalized_codes, start_date, end_date),
        )
        rows = cur.fetchall()
    if not rows:
        return pd.DataFrame()
    history = pd.DataFrame.from_records(rows).pivot(
        index="date", columns="code", values="closing_price")
    history.index = pd.to_datetime(history.index)
    history.index.name = "Date"
    return history.sort_index()


def write_statistics(stats: dict[str, float], valuation_date: date | None = None):
    with get_connection() as conn, conn.cursor() as cur:
        portfolio = get_active_portfolio(cur)
        valuation = get_latest_valuation_row(cur, portfolio["id"])
        target_date = _as_date(valuation_date or valuation["valuation_date"])

        cur.execute(
            """
            UPDATE portfolio_data_valuation_date
            SET
                mean_return = %s,
                standard_deviation = %s,
                skewness = %s,
                kurtosis_excess = %s,
                confidence_level = %s,
                var = %s,
                cvar = %s,
                var_cf = %s,
                cvar_cf = %s,
                maximum_drawdown = %s,
                position_value_pc_c = COALESCE(%s, position_value_pc_c),
                total_expense_ratio = COALESCE(%s, total_expense_ratio),
                accum_expenses_since_last_nav_pc = COALESCE(%s, accum_expenses_since_last_nav_pc),
                total_liabilities_pc = COALESCE(%s, total_liabilities_pc),
                estimated_portfolio_value_pc_a = COALESCE(%s, estimated_portfolio_value_pc_a),
                swap_points_one_day_pc = COALESCE(%s, swap_points_one_day_pc),
                cvar_cf_with_swap_points_pc_b = COALESCE(%s, cvar_cf_with_swap_points_pc_b),
                b_divided_a_percentage = COALESCE(%s, b_divided_a_percentage),
                leverage_c_divided_a = COALESCE(%s, leverage_c_divided_a)
            WHERE portfolio_id = %s AND valuation_date = %s
            """,
            (
                float(stats["mean"]),
                float(stats["sd"]),
                float(stats["skewness"]),
                float(stats["kurtosis"]),
                float(stats["conf_level"]),
                float(stats["var"]),
                float(stats["cvar"]),
                float(stats["var_cf"]),
                float(stats["cvar_cf"]),
                stats.get("maximum_drawdown"),
                stats.get("position_value_pc_c"),
                stats.get("total_expense_ratio"),
                stats.get("accum_expenses_since_last_nav_pc"),
                stats.get("total_liabilities_pc"),
                stats.get("estimated_portfolio_value_pc_a"),
                stats.get("swap_points_one_day_pc"),
                stats.get("cvar_cf_with_swap_points_pc_b"),
                stats.get("b_divided_a_percentage"),
                stats.get("leverage_c_divided_a"),
                int(portfolio["id"]),
                target_date,
            ),
        )
        conn.commit()


def _get_portfolio_accounting(portfolio, valuation, nav, valuation_date, total_pos_eur):
    """Computes fees, liabilities, and net asset values."""
    nav_total_assets = _value(
        nav, "total_assets_euros_pc", "total_assets_euros")
    nav_liabilities = _value(nav, "liabilities_pc", "liabilities_euros")

    mgmt_fee = float(portfolio["management_fee"] or 0.0)
    admin_fee = float(portfolio["administration_fee"] or 0.0)

    days_since_nav = max((valuation_date - _as_date(nav["nav_date"])).days, 0)
    total_expense_ratio = mgmt_fee + admin_fee
    accrual_expenses = -(nav_total_assets *
                         total_expense_ratio * days_since_nav / 365.0)

    total_liabilities = _value(valuation, "total_liabilities_pc", default=(
        nav_liabilities + accrual_expenses))

    cash = float(valuation.get("cash_amount") or 0.0)
    unrealized = _value(valuation, "unrealised_results_pc",
                        "valuation_date_unrealised_results")

    total_net_assets = _value(valuation, "estimated_portfolio_value_pc_a", default=(
        cash + unrealized + total_liabilities))

    cvar_cf_val = float(valuation["cvar_cf"] or 0.0)
    cvar_cf_euros = cvar_cf_val * total_pos_eur
    return {
        "cash": cash,
        "unrealized": unrealized,
        "total_liabilities": total_liabilities,
        "total_net_assets": total_net_assets,
        "total_expense_ratio": total_expense_ratio,
        "accrual_expenses": accrual_expenses,
        "cvar_cf_euros": cvar_cf_euros,
        "cvar_amount": cvar_cf_euros,
        "leverage": (total_pos_eur / total_net_assets) if total_net_assets else 0.0,
        "risk_to_nav": (cvar_cf_euros / total_net_assets * 100) if total_net_assets else 0.0
    }


def build_report_frames() -> tuple[pd.DataFrame, pd.DataFrame]:
    with get_connection() as conn, conn.cursor() as cur:
        portfolio, valuation, valuation_date, nav = _with_valuation(cur)
        base_currency = _get_portfolio_base_currency(cur, portfolio)
        ccy_label = _currency_display(base_currency)
        prices_by_code = _lookup_latest_prices(cur, valuation_date)
        positions = _positions_snapshot(cur, portfolio["id"], valuation_date)
        _apply_security_fee_defaults(portfolio, positions, prices_by_code, base_currency)
        # Portfolio values follow the same final fee-adjusted NAVs as the risk
        # calculations whenever the waterfall applies. Raw prices remain the
        # source for securities without a fee waterfall.
        from var_cvar.report_exports import fee_adjusted_history
        gross_history = get_portfolio_price_history(
            int(portfolio["id"]), valuation_date, include_benchmark=False)
        net_history, _, _ = fee_adjusted_history(
            int(portfolio["id"]), valuation_date, gross_history)
        valuation_prices = dict(prices_by_code)
        if not net_history.empty:
            final_net_prices = net_history.iloc[-1]
            for row in positions:
                if bool(row.get("apply_fee_waterfall")) and row["code"] in final_net_prices:
                    valuation_prices[row["code"]] = float(final_net_prices[row["code"]])
        total_pos_eur = 0.0
        total_eq_eur = 0.0
        for row in positions:
            code = row["code"]
            sign = 1.0 if int(row["long_short"]) == 1 else -1.0
            qty = float(row["nbr_lots"]) * sign
            value_eur = abs(qty * float(valuation_prices.get(code, 0.0)))

            total_pos_eur += value_eur
            total_eq_eur += value_eur

        total_pos_eur += abs(float(valuation.get("cash_amount") or 0.0))
        total_eq_eur += abs(float(valuation.get("cash_amount") or 0.0))
        valuation["estimated_portfolio_value_pc_a"] = total_pos_eur

        acct = _get_portfolio_accounting(portfolio, valuation, nav, valuation_date, total_pos_eur)

        cur.execute(
            """
            UPDATE portfolio_data_valuation_date
            SET
                position_value_pc_c = %s,
                total_expense_ratio = %s,
                accum_expenses_since_last_nav_pc = %s,
                total_liabilities_pc = %s,
                estimated_portfolio_value_pc_a = %s,
                swap_points_one_day_pc = %s,
                cvar_cf_with_swap_points_pc_b = %s,
                b_divided_a_percentage = %s,
                leverage_c_divided_a = %s
            WHERE portfolio_id = %s AND valuation_date = %s
            """,
            (
                total_pos_eur,
                acct["total_expense_ratio"],
                acct["accrual_expenses"],
                acct["total_liabilities"],
                acct["total_net_assets"],
                0.0,
                acct["cvar_amount"],
                acct["risk_to_nav"],
                acct["leverage"],
                int(portfolio["id"]),
                valuation_date,
            ),
        )
        conn.commit()

        # Define report rows as data first, then format. This makes the UI logic
        # easier to maintain and the JavaScript/Template side cleaner.
        stats_data = [
            ("Report date", valuation_date.strftime("%Y-%m-%d")),
            ("Last NAV date", _as_date(nav["nav_date"]).strftime("%Y-%m-%d")),
            (f"Last total NAV ({ccy_label})", _value(
                nav, 'total_assets_euros_pc', 'total_assets_euros')),
            (None, None), (None, None), (None, None), (None, None), (None, None),
            ("Portfolio Statistics", "Value"),
            ("Daily mean return (%)", float(
                valuation['mean_return'] or 0.0) * 100),
            ("Daily standard deviation (%)", float(
                valuation['standard_deviation'] or 0.0) * 100),
            ("Skewness", float(valuation['skewness'] or 0.0)),
            ("Excess kurtosis", float(valuation['kurtosis_excess'] or 0.0)),
            (None, None), (None, None), (None, None), (None, None), (None, None),
        ]

        risk_data = [
            (f"Total cash ({ccy_label})", acct['cash']),
            (f"Unrealised results ({ccy_label})", acct['unrealized']),
            (f"Total liabilities ({ccy_label})", acct['total_liabilities']),
            (f"Total net assets ({ccy_label}) (a)", acct['total_net_assets']),
            (f"Position value ({ccy_label})", total_pos_eur),
            ("Equity positions (%)", (total_eq_eur /
             total_pos_eur * 100) if total_pos_eur else 0.0),
            ("Leverage (x)", acct['leverage']),
            (None, None),
            ("Risk Measures", "Values"),
            ("VaR (%)", float(valuation['var'] or 0.0) * 100),
            ("VaR-CF (%)", float(valuation['var_cf'] or 0.0) * 100),
            ("CVaR (%)", float(valuation['cvar'] or 0.0) * 100),
            ("CVaR-CF (%)", float(valuation['cvar_cf'] or 0.0) * 100),
            (f"CVaR_CF ({ccy_label})", acct['cvar_cf_euros']),
            (f"CVaR_CF ({ccy_label}) (b)", acct['cvar_amount']),
            ("(b) / (a) * 100 (%)", acct['risk_to_nav']),
        ]

        def _fmt(val):
            if val is None:
                return ""
            if isinstance(val, str):
                return val
            return f"{val:,.3f}" if abs(val) < 10 else f"{val:,.2f}"

        left_rows = [(_fmt(k), _fmt(v)) for k, v in stats_data]
        right_rows = [(_fmt(k), _fmt(v)) for k, v in risk_data]

        df_left = pd.DataFrame(left_rows, columns=["Reference", "Value"])
        df_right = pd.DataFrame(right_rows, columns=["Portfolio", "Values"])
        return df_left, df_right
