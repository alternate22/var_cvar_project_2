"""Create Excel file of the portfolio analytics report."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

from var_cvar.analytics_metrics import (
    drawdown_history,
    dynamic_return_contributions,
    excluded_portfolio_log_returns,
    portfolio_nav_from_units,
    risk_window_metrics,
    virtual_units_from_target_capital,
    window_definitions,
)
from var_cvar.database import get_connection


def _security_terms(cur, portfolio_id: int, valuation_date: date):
    """Return complete fee/waterfall terms at every relevant effective date.

    Fee types are independently effective-dated in the normalized model, so a
    term row is assembled from the latest value of each type at that date.
    """
    cur.execute(
        """WITH change_dates AS (
                 SELECT ps.id AS portfolio_security_id, r.effective_from
                 FROM portfolio_securities ps JOIN portfolio_security_fee_rates r ON r.portfolio_security_id=ps.id
                 WHERE ps.portfolio_id=%s AND r.effective_from<=%s
                 UNION
                 SELECT ps.id, prm.effective_from
                 FROM portfolio_securities ps JOIN portfolio_security_parameters prm ON prm.portfolio_security_id=ps.id
                 WHERE ps.portfolio_id=%s AND prm.effective_from<=%s
             )
             SELECT ps.security_id, d.effective_from,
                    COALESCE((SELECT fee_value FROM portfolio_security_fee_rates WHERE portfolio_security_id=ps.id AND fee_type='MANAGER_PERFORMANCE' AND effective_from<=d.effective_from ORDER BY effective_from DESC LIMIT 1),0) AS manager_performance_fee,
                    COALESCE((SELECT fee_value FROM portfolio_security_fee_rates WHERE portfolio_security_id=ps.id AND fee_type='AMC_PERFORMANCE' AND effective_from<=d.effective_from ORDER BY effective_from DESC LIMIT 1),0) AS amc_performance_fee,
                    COALESCE((SELECT fee_value FROM portfolio_security_fee_rates WHERE portfolio_security_id=ps.id AND fee_type='AMC_MANAGEMENT' AND effective_from<=d.effective_from ORDER BY effective_from DESC LIMIT 1),0) AS amc_management_fee,
                    COALESCE((SELECT boolean_value FROM portfolio_security_parameters WHERE portfolio_security_id=ps.id AND parameter_code='WATERFALL_ENABLED' AND effective_from<=d.effective_from ORDER BY effective_from DESC LIMIT 1),FALSE) AS apply_fee_waterfall
             FROM change_dates d JOIN portfolio_securities ps ON ps.id=d.portfolio_security_id
             ORDER BY ps.security_id,d.effective_from""",
        (portfolio_id, valuation_date, portfolio_id, valuation_date),
    )
    return cur.fetchall()


def _cash_amount_series(index, cash_history):
    """Align dated portfolio cash amounts to the valuation dates in the index."""
    date_index = pd.DatetimeIndex(pd.to_datetime(index))
    cash_rows = sorted(
        cash_history, key=lambda row: pd.to_datetime(row["date"]))
    next_row = 0
    current_amount = 0.0
    amounts: list[float] = []
    for day in date_index:
        while next_row < len(cash_rows) and pd.to_datetime(cash_rows[next_row]["date"]) <= day:
            current_amount = float(cash_rows[next_row]["amount"])
            next_row += 1
        amounts.append(current_amount)
    return pd.Series(amounts, index=date_index, dtype=float, name="Cash")


def _report_data(portfolio_id: int, valuation_date: date):
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT p.portfolio_name,p.currency_id,v.*
               FROM portfolios p JOIN portfolio_data_valuation_date v ON v.portfolio_id=p.id
               WHERE p.id=%s AND v.valuation_date=%s ORDER BY v.id DESC LIMIT 1""",
            (portfolio_id, valuation_date),
        )
        valuation = cur.fetchone()
        if not valuation:
            raise RuntimeError(
                "No valuation record exists for the selected portfolio and date.")
        cur.execute(
            """SELECT s.code,s.security_name,s.asset_class,pp.nbr_lots,pp.long_short,
                      s.id AS security_id, px.closing_price
               FROM portfolio_positions pp JOIN portfolio_securities ps ON ps.id=pp.portfolio_security_id
               JOIN securities s ON s.id=ps.security_id
               LEFT JOIN LATERAL (
                 SELECT closing_price FROM prices WHERE security_id=s.id AND date<=pp.effective_from
                 ORDER BY date DESC LIMIT 1
               ) px ON TRUE
               WHERE ps.portfolio_id=%s AND pp.effective_from=%s ORDER BY s.code""",
            (portfolio_id, valuation_date),
        )
        positions = cur.fetchall()
        cur.execute(
            """SELECT pp.effective_from AS date,s.code,s.asset_class,pp.nbr_lots,pp.long_short,s.id AS security_id
               FROM portfolio_positions pp JOIN portfolio_securities ps ON ps.id=pp.portfolio_security_id
               JOIN securities s ON s.id=ps.security_id
               WHERE ps.portfolio_id=%s AND pp.effective_from<=%s ORDER BY pp.effective_from,s.code""",
            (portfolio_id, valuation_date),
        )
        position_history = cur.fetchall()
        cur.execute(
            "SELECT date,amount FROM portfolio_cash_balances WHERE portfolio_id=%s AND date<=%s ORDER BY date",
            (portfolio_id, valuation_date),
        )
        cash_history = cur.fetchall()
        valuation["cash_amount"] = float(
            cash_history[-1]["amount"]) if cash_history else 0.0
        security_terms = _security_terms(cur, portfolio_id, valuation_date)
        current_terms = {}
        for term in security_terms:
            if term["effective_from"] <= valuation_date:
                current_terms[int(term["security_id"])] = term
        for position in positions:
            term = current_terms.get(int(position["security_id"]), {})
            position["manager_performance_fee"] = term.get(
                "manager_performance_fee", 0)
            position["amc_performance_fee"] = term.get(
                "amc_performance_fee", 0)
            position["amc_management_fee"] = term.get("amc_management_fee", 0)
            position["apply_fee_waterfall"] = term.get(
                "apply_fee_waterfall", False)
            position["terms_effective_from"] = term.get("effective_from")
        cur.execute(
            """SELECT p.date,s.code,p.closing_price
               FROM prices p JOIN securities s ON s.id=p.security_id
               WHERE p.date<=%s AND s.asset_class <> 'cash' AND EXISTS(
                 SELECT 1 FROM portfolio_positions pp JOIN portfolio_securities ps ON ps.id=pp.portfolio_security_id
                 WHERE ps.portfolio_id=%s AND pp.effective_from=%s AND ps.security_id=s.id)
               ORDER BY p.date,s.code""",
            (valuation_date, portfolio_id, valuation_date),
        )
        prices = pd.DataFrame.from_records(cur.fetchall())
        cur.execute(
            """SELECT COALESCE(sys.trading_days_per_year,252) AS trading_days_per_year,
                      COALESCE(sys.window_6m_observations,126) AS window_6m_observations,
                      COALESCE(sys.window_1y_observations,252) AS window_1y_observations,
                      COALESCE(sys.window_2y_observations,504) AS window_2y_observations,
                      rf.value_numeric AS annual_rate, b.id AS benchmark_security_id,
                      b.code AS benchmark_code, b.security_name AS benchmark_name
               FROM portfolios p
               LEFT JOIN LATERAL (
                 SELECT MAX(value_numeric) FILTER (WHERE parameter_code='TRADING_DAYS_PER_YEAR') trading_days_per_year,
                        MAX(value_numeric) FILTER (WHERE parameter_code='WINDOW_6M_OBSERVATIONS') window_6m_observations,
                        MAX(value_numeric) FILTER (WHERE parameter_code='WINDOW_1Y_OBSERVATIONS') window_1y_observations,
                        MAX(value_numeric) FILTER (WHERE parameter_code='WINDOW_2Y_OBSERVATIONS') window_2y_observations
                 FROM (SELECT DISTINCT ON (parameter_code) parameter_code,value_numeric FROM system_parameter_values WHERE effective_from<=%s ORDER BY parameter_code,effective_from DESC) x
               ) sys ON TRUE
               LEFT JOIN LATERAL (
                 SELECT value_numeric FROM currency_parameter_values
                 WHERE currency_id=p.currency_id AND parameter_code='RISK_FREE_RATE' AND effective_from<=%s
                 ORDER BY effective_from DESC LIMIT 1
               ) rf ON TRUE
               LEFT JOIN LATERAL (
                 SELECT security_id FROM portfolio_benchmarks
                 WHERE portfolio_id=p.id AND effective_from<=%s
                 ORDER BY effective_from DESC LIMIT 1
               ) pb ON TRUE
               LEFT JOIN securities b ON b.id=pb.security_id
               WHERE p.id=%s""",
            (valuation_date, valuation_date, valuation_date, portfolio_id),
        )
        analysis_config = cur.fetchone()
        cur.execute(
            """SELECT ps.security_id, prm.effective_from, prm.numeric_value AS target_capital
               FROM portfolio_security_parameters prm JOIN portfolio_securities ps ON ps.id=prm.portfolio_security_id
               WHERE ps.portfolio_id=%s AND prm.parameter_code='TARGET_CAPITAL' AND prm.effective_from<=%s
               ORDER BY ps.security_id,prm.effective_from""",
            (portfolio_id, valuation_date),
        )
        allocation_rows = cur.fetchall()
        cur.execute(
            """SELECT effective_from,target_capital FROM portfolio_liquidity_allocations
               WHERE portfolio_id=%s AND effective_from<=%s ORDER BY effective_from""",
            (portfolio_id, valuation_date),
        )
        liquidity_rows = cur.fetchall()
        benchmark_history = pd.DataFrame(columns=["date", "closing_price"])
        if analysis_config and analysis_config.get("benchmark_security_id"):
            cur.execute(
                """SELECT date,closing_price AS closing_price FROM prices
                   WHERE security_id=%s AND date<=%s ORDER BY date""",
                (analysis_config["benchmark_security_id"], valuation_date),
            )
            benchmark_history = pd.DataFrame.from_records(cur.fetchall())
    prices = prices.pivot(index="date", columns="code",
                          values="closing_price").sort_index()
    terms_by_security = {}
    for term in security_terms:
        terms_by_security.setdefault(int(term["security_id"]), []).append(term)
    fee_rows, fee_nav_rows = _fee_waterfall(
        prices, positions, terms_by_security)
    net_prices = _net_prices_frame(fee_rows, prices.columns)

    def actual_positions_at(start_date):
        active = {}
        for row in position_history:
            if row["date"] <= start_date:
                active[row["code"]] = row
        return list(active.values())

    actual_initial_positions = actual_positions_at(net_prices.index[0])
    if not actual_initial_positions:
        raise RuntimeError(
            "No actual position snapshot is effective on the first price date.")
    actual_units = {
        row["code"]: float(row["nbr_lots"]) *
        (1.0 if int(row["long_short"]) else -1.0)
        for row in actual_initial_positions
        if str(row.get("asset_class") or "").lower() != "cash"
    }
    cash_amounts = _cash_amount_series(net_prices.index, cash_history)
    net_portfolio_nav = portfolio_nav_from_units(
        net_prices, actual_units, cash_amounts)
    fee_nav_rows = [
        {"Date": pd.to_datetime(idx).date(
        ), "Estimated portfolio NAV after fees": float(value)}
        for idx, value in net_portfolio_nav.items()
    ]
    returns = np.log(net_prices / net_prices.shift(1)).dropna()
    trading_days = int(analysis_config["trading_days_per_year"])
    window_6m = int(analysis_config["window_6m_observations"])
    window_1y = int(analysis_config["window_1y_observations"])
    window_2y = int(analysis_config["window_2y_observations"])
    risk_free_rate = float(analysis_config["annual_rate"]) if analysis_config.get(
        "annual_rate") is not None else None
    allocation_history: dict[int, list[dict]] = {}
    for allocation in allocation_rows:
        allocation_history.setdefault(
            int(allocation["security_id"]), []).append(allocation)

    def allocation_at(start_date):
        allocated = {}
        for position in positions:
            active = [r for r in allocation_history.get(
                int(position["security_id"]), []) if r["effective_from"] <= start_date]
            if active:
                allocated[position["code"]] = float(
                    active[-1]["target_capital"])
        active_liquidity = [
            r for r in liquidity_rows if r["effective_from"] <= start_date]
        liquidity = float(
            active_liquidity[-1]["target_capital"]) if active_liquidity else 0.0
        return allocated, liquidity

    benchmark_log_returns = None
    benchmark_rows = []
    if not benchmark_history.empty:
        benchmark_series = benchmark_history.set_index(
            "date")["closing_price"].astype(float).sort_index()
        benchmark_log_returns = np.log(
            benchmark_series / benchmark_series.shift(1)).dropna()
        benchmark_rows = [
            {"Date": idx, "Benchmark": analysis_config["benchmark_code"], "Close": float(value),
             "Rebased": float(value / benchmark_series.iloc[0] * 100),
             "Log return": float(benchmark_log_returns.get(idx)) if idx in benchmark_log_returns.index else None}
            for idx, value in benchmark_series.items()
        ]
    cash_value = float(cash_history[-1]["amount"]) if cash_history else 0.0
    values = np.array([
        abs(float(p["nbr_lots"]) * (1 if int(p["long_short"]) else -1)
            * float(net_prices[p["code"]].iloc[-1] if p["code"] in net_prices else 0))
        for p in positions
    ], dtype=float)
    total_exposure = values.sum() + abs(cash_value)
    if total_exposure:
        weights = values / total_exposure
    else:
        weights = np.full(len(positions), 1 / max(len(positions), 1))
    stats_rows = []
    for code in returns.columns:
        series = returns[code]
        wealth = np.exp(series.cumsum())
        drawdown = wealth / wealth.cummax() - 1
        stats_rows.append({
            "Code": code,
            "Mean daily log return": float(series.mean()),
            "Daily volatility": float(series.std(ddof=1)),
            "Annualized mean": float(series.mean() * trading_days),
            "Maximum drawdown": float(drawdown.min()),
        })
    portfolio_returns = np.log(
        net_portfolio_nav / net_portfolio_nav.shift(1)).dropna()
    portfolio_mdd = float(
        (net_portfolio_nav / net_portfolio_nav.cummax() - 1).min()) if len(net_portfolio_nav) else 0
    # ODS Calmar uses each horizon's tail of the drawdown series calculated
    # from the complete portfolio NAV history; it does not reset the running
    # peak at the beginning of a shorter horizon.
    full_portfolio_drawdown = net_portfolio_nav / net_portfolio_nav.cummax() - 1.0
    # ODS comparative tables omit cash, whose zero-return series has no useful
    # correlation or marginal higher-moment contribution.  The portfolio NAV
    # still includes it where it is held.
    analysis_codes = [
        str(position["code"])
        for position in positions
        if not str(position["code"]).upper().startswith("CASH_")
        and str(position.get("asset_class") or "").upper() != "CASH"
    ]
    correlation_returns = returns.reindex(columns=analysis_codes)
    if benchmark_log_returns is not None and analysis_config.get("benchmark_code"):
        correlation_returns = pd.concat(
            [correlation_returns, benchmark_log_returns.rename(str(analysis_config["benchmark_code"]))], axis=1
        )
    correlations = correlation_returns.corr()
    portfolio_skew = float(portfolio_returns.skew())
    portfolio_kurtosis = float(portfolio_returns.kurt())
    marginal_rows = [{"Statistic": "Skewness",
                      "Total portfolio": portfolio_skew}]
    marginal_kurt = {"Statistic": "Excess kurtosis",
                     "Total portfolio": portfolio_kurtosis}
    excluded_returns = excluded_portfolio_log_returns(
        net_prices, actual_initial_positions, cash_amounts)
    for code in analysis_codes:
        if code not in excluded_returns:
            excluded = pd.Series(dtype=float)
        else:
            excluded = excluded_returns[code].reindex(portfolio_returns.index)
        excluded_skew = float(excluded.skew()) if len(excluded) else 0.0
        excluded_kurtosis = float(excluded.kurt()) if len(excluded) else 0.0
        marginal_rows[0][f"Excluding {code}"] = excluded_skew
        marginal_rows[0][f"{code} marginal"] = portfolio_skew - excluded_skew
        marginal_kurt[f"Excluding {code}"] = excluded_kurtosis
        marginal_kurt[f"{code} marginal"] = portfolio_kurtosis - \
            excluded_kurtosis
    marginal_rows.append(marginal_kurt)
    performance_rows = []
    for code in returns.columns:
        means = []
        for observations in (window_6m, window_1y, window_2y):
            means.append(float(returns[code].tail(
                observations).mean() * trading_days) if len(returns) else 0.0)
        performance_rows.append({
            "Code": code, "Annualized mean 6M": means[0], "Annualized mean 1Y": means[1],
            "Annualized mean 2Y": means[2], "2Y minus 6M": means[2] - means[0],
            "1Y minus 6M": means[1] - means[0],
        })

    security_drawdown_rows = []
    for code in net_prices.columns:
        history = drawdown_history(
            net_prices[code], "Net NAV").reset_index(names="Date")
        history.insert(1, "Code", code)
        security_drawdown_rows.extend(history.to_dict("records"))
    portfolio_drawdown_rows = drawdown_history(
        net_portfolio_nav, "Portfolio NAV").reset_index(names="Date").to_dict("records")

    risk_window_rows = []
    contribution_rows = []
    windows = window_definitions(
        len(net_portfolio_nav) - 1, window_6m, window_1y, window_2y)
    for label, observations in windows:
        if label == "All observations":
            window_prices = net_prices
            window_nav = net_portfolio_nav
            virtual_positions = actual_initial_positions
        else:
            if len(net_prices) < observations + 1:
                continue
            window_prices = net_prices.iloc[-(observations + 1):]
            start_date = window_prices.index[0]
            target_capital, liquidity = allocation_at(start_date)
            if not target_capital and not liquidity:
                raise RuntimeError(
                    f"No target-capital allocation is effective for {label} starting {pd.to_datetime(start_date).date()}.")
            units = virtual_units_from_target_capital(
                window_prices, start_date, target_capital)
            window_nav = portfolio_nav_from_units(
                window_prices, units, liquidity)
            virtual_positions = [
                {"code": code, "nbr_lots": quantity, "long_short": 1}
                for code, quantity in units.items()
            ]
        window_returns = np.log(window_nav / window_nav.shift(1)).dropna()
        metrics_for_window = risk_window_metrics(
            window_returns,
            trading_days,
            float(valuation.get("confidence_level") or 0.99),
            risk_free_rate,
            window_nav,
            benchmark_log_returns,
        )
        horizon_drawdown = full_portfolio_drawdown.reindex(
            window_nav.index).dropna()
        ods_mdd = float(horizon_drawdown.min()
                        ) if not horizon_drawdown.empty else 0.0
        metrics_for_window["Maximum drawdown"] = ods_mdd
        annual_mean = float(metrics_for_window.get("Annualized mean") or 0.0)
        metrics_for_window["Calmar ratio"] = annual_mean / - \
            ods_mdd if ods_mdd < 0 else None
        risk_window_rows.append({
            "Window": label,
            "Start date": pd.to_datetime(window_prices.index[0]).date(),
            "End date": pd.to_datetime(window_prices.index[-1]).date(),
            "Risk-free rate": risk_free_rate,
            "Benchmark": analysis_config.get("benchmark_code"),
            **metrics_for_window,
        })
        contribution_cash = cash_amounts.reindex(window_prices.index) if label == "All observations" else liquidity
        contribution = dynamic_return_contributions(
            window_prices, virtual_positions, contribution_cash)
        contribution = contribution.reindex(window_returns.index)
        if not np.allclose(contribution.sum(axis=1, min_count=len(contribution.columns)),
                           window_returns, rtol=1e-10, atol=1e-12):
            raise RuntimeError(f"Log-return contributions do not reconcile for {label}.")
        for code in contribution.columns:
            series = contribution[code].dropna()
            if series.empty:
                continue
            portfolio_for_contribution = window_returns.reindex(series.index)
            component_vol = None
            portfolio_sd = float(portfolio_for_contribution.std(ddof=1)) if len(
                portfolio_for_contribution) > 1 else 0.0
            if len(series) > 1 and portfolio_sd:
                component_vol = float(series.cov(
                    portfolio_for_contribution, ddof=1) / portfolio_sd * np.sqrt(trading_days))
            contribution_rows.append({
                "Window": label,
                "Code": code,
                "Annualized return contribution": float(series.mean() * trading_days),
                "Annualized volatility contribution": component_vol,
            })
    metrics = [
        ("Valuation date", valuation_date.isoformat()),
        ("Confidence level", valuation.get("confidence_level")),
        ("Mean return", valuation.get("mean_return")),
        ("Standard deviation", valuation.get("standard_deviation")),
        ("Skewness", valuation.get("skewness")),
        ("Excess kurtosis", valuation.get("kurtosis_excess")),
        ("VaR", valuation.get("var")),
        ("CVaR", valuation.get("cvar")),
        ("VaR Cornish-Fisher", valuation.get("var_cf")),
        ("CVaR Cornish-Fisher", valuation.get("cvar_cf")),
        ("Maximum drawdown", portfolio_mdd),
        ("Total expense ratio", valuation.get("total_expense_ratio")),
        ("Estimated portfolio value", valuation.get(
            "estimated_portfolio_value_pc_a")),
        ("Leverage", valuation.get("leverage_c_divided_a")),
    ]
    position_rows = []
    for i, p in enumerate(positions):
        position_rows.append({
            "Code": p["code"], "Security": p["security_name"], "Asset class": p["asset_class"],
            "Units": float(p["nbr_lots"]),
            "Price": float(net_prices[p["code"]].iloc[-1]) if p["code"] in net_prices else p["closing_price"],
            "Weight": float(weights[i]), "Manager performance fee": p["manager_performance_fee"],
            "AMC performance fee": p["amc_performance_fee"], "AMC management fee": p["amc_management_fee"],
            "Calculate fee-adjusted NAV": bool(p["apply_fee_waterfall"]),
            "Terms valid from": p["terms_effective_from"],
        })
    if cash_value:
        position_rows.append({
            "Code": "Cash", "Security": "Portfolio cash balance", "Asset class": "Cash",
            "Units": cash_value, "Price": None, "Weight": abs(cash_value) / total_exposure if total_exposure else 0.0,
            "Manager performance fee": 0, "AMC performance fee": 0, "AMC management fee": 0,
            "Calculate fee-adjusted NAV": False, "Terms valid from": None,
        })
    return (str(valuation["portfolio_name"]), metrics, position_rows, stats_rows,
            correlations, marginal_rows, performance_rows, fee_rows, fee_nav_rows,
            security_drawdown_rows, portfolio_drawdown_rows, risk_window_rows,
            contribution_rows, benchmark_rows)


def _fee_terms_for_date(terms, date_value):
    active = None
    for term in terms:
        if term["effective_from"] <= date_value:
            active = term
        else:
            break
    if active is None:
        return 0.0, 0.0, 0.0, False
    return (
        float(active["manager_performance_fee"]), float(
            active["amc_performance_fee"]),
        float(active["amc_management_fee"]),
        bool(active.get("apply_fee_waterfall", False)),
    )


def _fee_waterfall(prices, positions, terms_by_security):
    detail_rows = []
    portfolio_rows = []
    if prices.empty:
        return detail_rows, portfolio_rows
    net_by_code = {}
    position_by_code = {p["code"]: p for p in positions}
    for code in prices.columns:
        pos = position_by_code.get(code)
        if not pos:
            continue
        gross = prices[code].dropna()
        terms = terms_by_security.get(int(pos["security_id"]), [])
        previous_manager_hwm = None
        previous_amc_hwm = None
        previous_net_amc = None
        previous_gross = None
        previous_date = None
        security_net = {}
        for i, (date_value, raw_price) in enumerate(gross.items()):
            day = date_value.date() if isinstance(date_value, pd.Timestamp) else date_value
            price = float(raw_price)
            manager_fee_rate, amc_fee_rate, amc_management_rate, apply_fee_waterfall = _fee_terms_for_date(
                terms, day)
            if not apply_fee_waterfall:
                security_net[date_value] = price
                detail_rows.append({
                    "Date": day, "Code": code, "Gross price": price,
                    "NAV before fees": price, "AMC management fee per unit": 0.0,
                    "After management fee": price, "Manager performance fee per unit": 0.0,
                    "After manager performance fee": price, "AMC performance fee per unit": 0.0,
                    "Net AMC NAV": price, "Manager performance fee HWM": price,
                    "AMC performance fee HWM": price,
                    "Fee-adjusted NAV enabled": False,
                })
                previous_gross = price
                previous_net_amc = price
                previous_date = day
                continue
            days = 1 if previous_date is None else max(
                (day - previous_date).days, 1)
            if previous_net_amc is None:
                before_fees = price
            else:
                before_fees = previous_net_amc * (price / previous_gross)
            management_charge = before_fees * amc_management_rate * days / 365.0
            after_management = before_fees - management_charge
            is_fee_day = date_value.weekday() == 4
            if not is_fee_day and i + 1 < len(gross):
                next_date = gross.index[i + 1]
                is_fee_day = date_value.isocalendar(
                )[:2] != next_date.isocalendar()[:2]
            manager_charge = 0.0
            amc_charge = 0.0
            if previous_manager_hwm is None or previous_amc_hwm is None:
                after_manager = after_management
                after_amc = after_manager
                current_manager_hwm = after_amc
                current_amc_hwm = after_amc
            elif is_fee_day:
                manager_charge = max(
                    after_management - previous_manager_hwm, 0.0) * manager_fee_rate
                after_manager = after_management - manager_charge
                amc_charge = max(
                    after_manager - previous_amc_hwm, 0.0) * amc_fee_rate
                after_amc = after_manager - amc_charge
                current_manager_hwm = max(previous_manager_hwm, after_amc)
                current_amc_hwm = max(previous_amc_hwm, after_amc)
            else:
                after_manager = after_management
                after_amc = after_manager
                current_manager_hwm = previous_manager_hwm
                current_amc_hwm = previous_amc_hwm
            security_net[date_value] = after_amc
            detail_rows.append({
                "Date": day, "Code": code, "Gross price": price,
                "NAV before fees": before_fees, "AMC management fee per unit": management_charge,
                "After management fee": after_management,
                "Manager performance fee per unit": manager_charge,
                "After manager performance fee": after_manager,
                "AMC performance fee per unit": amc_charge,
                "Net AMC NAV": after_amc,
                "Manager performance fee HWM": current_manager_hwm,
                "AMC performance fee HWM": current_amc_hwm,
                "Fee-adjusted NAV enabled": True,
            })
            previous_gross = price
            previous_net_amc = after_amc
            previous_manager_hwm = current_manager_hwm
            previous_amc_hwm = current_amc_hwm
            previous_date = day
        net_by_code[code] = security_net
    for date_value in prices.index:
        total = 0.0
        for code, values in net_by_code.items():
            if date_value not in values:
                continue
            pos = position_by_code[code]
            sign = 1 if int(pos["long_short"]) else -1
            total += float(pos["nbr_lots"]) * sign * values[date_value]
        portfolio_date = date_value.date() if isinstance(
            date_value, pd.Timestamp) else date_value
        portfolio_rows.append(
            {"Date": portfolio_date, "Estimated portfolio NAV after fees": total})
    return detail_rows, portfolio_rows


def _net_prices_frame(fee_rows, columns):
    if not fee_rows:
        return pd.DataFrame(columns=columns)
    frame = pd.DataFrame(fee_rows).pivot(
        index="Date", columns="Code", values="Net AMC NAV").sort_index()
    return frame.reindex(columns=list(columns))


def _net_portfolio_nav_frame(fee_nav_rows):
    if not fee_nav_rows:
        return pd.Series(dtype=float, name="Estimated portfolio NAV after fees")
    return pd.DataFrame(fee_nav_rows).set_index("Date")["Estimated portfolio NAV after fees"].sort_index()


def _normal_comparison_values(returns: pd.Series, trading_days: int) -> dict[str, float | int]:
    """Return the ODS Normal Comparison measures for one return series."""
    series = pd.Series(returns, dtype=float).dropna()
    if len(series) < 2:
        return {"Observations": int(len(series))}
    mean = float(series.mean())
    standard_deviation = float(series.std(ddof=1))
    alpha = 0.01
    z_score = NormalDist().inv_cdf(alpha)
    historical_threshold = float(series.quantile(alpha))
    historical_cvar = float(series[series <= historical_threshold].mean())
    normal_cvar = mean - standard_deviation * NormalDist().pdf(z_score) / alpha
    historical_var = -historical_threshold
    normal_var = -(mean + z_score * standard_deviation)
    return {
        "Sample Mean (daily)": mean,
        "Sample Mean (annual)": mean * trading_days,
        "Sample SD (daily)": standard_deviation,
        "Sample SD (annual)": standard_deviation * np.sqrt(trading_days),
        "Skewness": float(series.skew()),
        "Excess Kurtosis": float(series.kurt()),
        "VaR loss (1%) (Historical)": historical_var,
        "VaR loss (1%) (Normal)": normal_var,
        "CVaR loss (1%) (Historical)": -historical_cvar,
        "CVaR loss (1%) (Normal)": -normal_cvar,
        "VaR loss (1%) (Historical-Normal)": historical_var - normal_var,
        "CVaR loss (1%) (Historical-Normal)": -historical_cvar - (-normal_cvar),
        "Observations": int(len(series)),
    }


def _mdd_summary_values(series: pd.Series) -> dict[str, object]:
    """Return the concise ODS-style maximum-drawdown summary for one NAV series."""
    clean = pd.Series(series, dtype=float).dropna()
    if clean.empty:
        return {}
    running_peak = clean.cummax()
    drawdown = clean / running_peak - 1.0
    trough_date = drawdown.idxmin()
    trough_position = int(clean.index.get_loc(trough_date))
    peak_value = float(running_peak.loc[trough_date])
    recovered = clean.iloc[trough_position + 1:]
    recovery_points = recovered[recovered >= peak_value]
    sessions_to_recovery = None
    if not recovery_points.empty:
        recovery_position = int(clean.index.get_loc(recovery_points.index[0]))
        # Match the ODS convention, which counts both trough and recovery
        # observations as sessions in the interval.
        sessions_to_recovery = recovery_position - trough_position + 1
    return {
        "Maximum Drawdown": float(-drawdown.loc[trough_date]),
        "MDD Peak Value": peak_value,
        "Date Trough Session": trough_date,
        "Sessions Trough-to-Recovery": sessions_to_recovery,
        "Price Observations": int(len(clean)),
    }


def fee_adjusted_history(portfolio_id: int, valuation_date: date, gross_prices: pd.DataFrame):
    """Return final net NAVs and aggregate net NAV for the supplied price history.

    Prices for securities whose active master-data flag is false pass through unchanged.
    The aggregate NAV uses the selected portfolio's units and final applicable prices.
    """
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.code,s.asset_class,pp.nbr_lots,pp.long_short,s.id AS security_id
               FROM portfolio_positions pp JOIN portfolio_securities ps ON ps.id=pp.portfolio_security_id JOIN securities s ON s.id=ps.security_id
               WHERE ps.portfolio_id=%s AND pp.effective_from=%s ORDER BY s.code""",
            (portfolio_id, valuation_date),
        )
        positions = cur.fetchall()
        cur.execute(
            """SELECT pp.effective_from AS date,s.code,s.asset_class,pp.nbr_lots,pp.long_short,s.id AS security_id
               FROM portfolio_positions pp JOIN portfolio_securities ps ON ps.id=pp.portfolio_security_id JOIN securities s ON s.id=ps.security_id
               WHERE ps.portfolio_id=%s AND pp.effective_from<=%s ORDER BY pp.effective_from,s.code""",
            (portfolio_id, valuation_date),
        )
        position_history = cur.fetchall()
        cur.execute(
            "SELECT date,amount FROM portfolio_cash_balances WHERE portfolio_id=%s AND date<=%s ORDER BY date",
            (portfolio_id, valuation_date),
        )
        cash_history = cur.fetchall()
        security_terms = _security_terms(cur, portfolio_id, valuation_date)
    if not positions:
        raise RuntimeError(
            "No positions exist for the selected portfolio and valuation date.")
    required_codes = [p["code"] for p in positions]
    missing = [code for code in required_codes if code not in gross_prices.columns]
    if missing:
        raise RuntimeError(
            f"Price history is missing portfolio securities: {', '.join(missing)}.")
    prices = gross_prices.loc[:, required_codes].copy().sort_index()
    initial_positions_by_code = {}
    for row in position_history:
        if pd.to_datetime(row["date"]) <= pd.to_datetime(prices.index[0]):
            initial_positions_by_code[row["code"]] = row
    initial_positions = list(initial_positions_by_code.values())
    if not initial_positions:
        raise RuntimeError(
            "No actual position snapshot is effective on the first price date.")
    terms_by_security = {}
    for term in security_terms:
        terms_by_security.setdefault(int(term["security_id"]), []).append(term)
    fee_rows, fee_nav_rows = _fee_waterfall(
        prices, initial_positions, terms_by_security)
    net_nav = _net_portfolio_nav_frame(fee_nav_rows)
    net_nav.index = pd.to_datetime(net_nav.index)
    cash_amounts = _cash_amount_series(net_nav.index, cash_history)
    net_nav = net_nav.add(cash_amounts, fill_value=0.0).rename(
        "Estimated portfolio NAV after fees")
    return _net_prices_frame(fee_rows, required_codes), net_nav, fee_rows


def export_reports(portfolio_id: int, valuation_date: date, report_dir: Path, base_name: str):
    from openpyxl import Workbook
    from openpyxl.chart import LineChart, Reference
    from openpyxl.chart.axis import DateAxis
    from openpyxl.styles import Font, PatternFill

    (portfolio_name, metrics, positions, stats, correlations, marginal_rows,
     performance_rows, fee_rows, fee_nav_rows, security_drawdowns,
     portfolio_drawdowns, risk_windows, return_contributions, benchmark_rows) = _report_data(portfolio_id, valuation_date)
    xlsx_path = report_dir / f"{base_name}.xlsx"

    fee_by_code: dict[str, dict] = {}
    dates = set()
    for row in fee_rows:
        code = str(row["Code"])
        day = row["Date"]
        fee_by_code.setdefault(code, {})[day] = row
        dates.add(day)
    all_codes = [str(row["Code"]) for row in positions]
    analysis_codes = [
        str(row["Code"])
        for row in positions
        if not str(row["Code"]).upper().startswith("CASH_")
        and str(row.get("Asset class") or "").upper() != "CASH"
    ]
    trading_days = 252
    all_window = next((row for row in risk_windows if row.get(
        "Window") == "All observations"), None)
    if all_window:
        daily_volatility = all_window.get("Daily volatility")
        annual_volatility = all_window.get("Annualized volatility")
        if daily_volatility and annual_volatility:
            trading_days = int(
                round((float(annual_volatility) / float(daily_volatility)) ** 2))

    workbook = Workbook()
    summary = workbook.active
    summary.title = "Summary"
    summary.append([f"{portfolio_name} Risk Report"])
    summary.append(["Measure", "Value"])
    for row in metrics:
        summary.append(list(row))
    for cell in summary[2]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="17365D")
    summary.column_dimensions["A"].width = 32
    summary.column_dimensions["B"].width = 22

    sheet = workbook.create_sheet("Positions and Fees")
    if positions:
        sheet.append(list(positions[0]))
        for row in positions:
            sheet.append(list(row.values()))
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="17365D")
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions

    sheet = workbook.create_sheet("Security Statistics")
    if stats:
        sheet.append(list(stats[0]))
        for row in stats:
            sheet.append(list(row.values()))
    sheet = workbook.create_sheet("Correlation Table")
    sheet.append(["Code", *list(correlations.columns)])
    for code, row in correlations.iterrows():
        sheet.append([code, *[None if pd.isna(v) else float(v) for v in row]])

    sheet = workbook.create_sheet("Normal Comparison")
    normal_rows_by_subject: dict[str, dict[str, float | int]] = {}
    for code in analysis_codes:
        net_navs = pd.Series(
            {day: float(row["Net AMC NAV"])
             for day, row in fee_by_code.get(code, {}).items()},
            dtype=float,
        ).sort_index()
        normal_rows_by_subject[code] = _normal_comparison_values(
            np.log(net_navs / net_navs.shift(1)).dropna(), trading_days)
    portfolio_nav = pd.Series(
        {row["Date"]: float(row["Estimated portfolio NAV after fees"])
         for row in fee_nav_rows},
        dtype=float,
    ).sort_index()
    normal_rows_by_subject["Portfolio"] = _normal_comparison_values(
        np.log(portfolio_nav / portfolio_nav.shift(1)).dropna(), trading_days)
    normal_measures = [
        "Sample Mean (daily)", "Sample Mean (annual)", "Sample SD (daily)", "Sample SD (annual)",
        "Skewness", "Excess Kurtosis", "VaR loss (1%) (Historical)", "VaR loss (1%) (Normal)",
        "CVaR loss (1%) (Historical)", "CVaR loss (1%) (Normal)",
        "VaR loss (1%) (Historical-Normal)", "CVaR loss (1%) (Historical-Normal)", "Observations",
    ]
    normal_subjects = [*analysis_codes, "Portfolio"]
    sheet.append(["Measure", *normal_subjects])
    for measure in normal_measures:
        sheet.append([measure, *[normal_rows_by_subject[subject].get(measure)
                     for subject in normal_subjects]])

    sheet = workbook.create_sheet("MDD")
    mdd_by_subject: dict[str, dict[str, object]] = {}
    for code in analysis_codes:
        net_navs = pd.Series(
            {day: float(row["Net AMC NAV"])
             for day, row in fee_by_code.get(code, {}).items()},
            dtype=float,
        ).sort_index()
        mdd_by_subject[code] = _mdd_summary_values(net_navs)
    mdd_by_subject["Portfolio"] = _mdd_summary_values(portfolio_nav)
    mdd_subjects = [*analysis_codes, "Portfolio"]
    sheet.append(["Measure", *mdd_subjects])
    for measure in ["Maximum Drawdown", "MDD Peak Value", "Date Trough Session", "Sessions Trough-to-Recovery", "Price Observations"]:
        sheet.append([measure, *[mdd_by_subject[subject].get(measure)
                     for subject in mdd_subjects]])
    sheet = workbook.create_sheet("Marginal Contributions")
    if marginal_rows:
        headers = list(marginal_rows[0])
        sheet.append(headers)
        for row in marginal_rows:
            sheet.append([row.get(h) for h in headers])
    sheet = workbook.create_sheet("Performance Evolution")
    evolution_windows = ["6M", "1Y", "2Y"]
    evolution_window_rows = {row["Window"]: row for row in risk_windows if row.get(
        "Window") in evolution_windows}

    def _security_window_stat(code: str, window: str, statistic: str) -> float | None:
        window_row = evolution_window_rows.get(window)
        if not window_row:
            return None
        series = pd.Series(
            {day: float(row["Net AMC NAV"])
             for day, row in fee_by_code.get(code, {}).items()},
            dtype=float,
        ).sort_index()
        start = window_row["Start date"]
        end = window_row["End date"]
        daily_returns = np.log(series / series.shift(1)).dropna()
        daily_returns = daily_returns.loc[(
            daily_returns.index > start) & (daily_returns.index <= end)]
        if daily_returns.empty:
            return None
        if statistic == "mean":
            return float(daily_returns.mean() * trading_days)
        return float(daily_returns.std(ddof=1) * np.sqrt(trading_days)) if len(daily_returns) > 1 else None

    def _evolution_row(code: str, values: dict[str, float | None]) -> list[object]:
        six_month = values.get("6M")
        one_year = values.get("1Y")
        two_year = values.get("2Y")
        return [
            code, six_month, one_year, two_year,
            two_year - six_month if two_year is not None and six_month is not None else None,
            one_year - six_month if one_year is not None and six_month is not None else None,
        ]

    evolution_headers = ["Security", "6M", "1Y", "2Y", "2Y - 6M", "1Y - 6M"]
    sheet.append(["Annualized Security Mean"])
    sheet.append(evolution_headers)
    for code in analysis_codes:
        sheet.append(_evolution_row(code, {window: _security_window_stat(
            code, window, "mean") for window in evolution_windows}))
    sheet.append([])
    sheet.append(["Annualized Security Volatility"])
    sheet.append(evolution_headers)
    for code in analysis_codes:
        sheet.append(_evolution_row(code, {window: _security_window_stat(
            code, window, "volatility") for window in evolution_windows}))
    sheet.append([])
    sheet.append(["Contribution to Portfolio Mean"])
    sheet.append(evolution_headers)
    contributions_by_window = {
        window: {row["Code"]: row.get("Annualized return contribution")
                 for row in return_contributions if row.get("Window") == window}
        for window in evolution_windows
    }
    for code in analysis_codes:
        sheet.append(_evolution_row(code, {window: contributions_by_window[window].get(
            code) for window in evolution_windows}))
    total_contributions = {
        window: sum(value for code, value in contributions_by_window[window].items(
        ) if code in analysis_codes and value is not None)
        for window in evolution_windows
    }
    sheet.append(_evolution_row(
        "Total security contributions", total_contributions))
    portfolio_means = {
        window: evolution_window_rows[window].get(
            "Annualized mean") if window in evolution_window_rows else None
        for window in evolution_windows
    }
    sheet.append(_evolution_row("Portfolio", portfolio_means))
    sheet.append([])
    sheet.append(["Component Contribution to Portfolio Volatility"])
    sheet.append(evolution_headers)
    volatility_contributions_by_window = {
        window: {row["Code"]: row.get("Annualized volatility contribution")
                 for row in return_contributions if row.get("Window") == window}
        for window in evolution_windows
    }
    for code in analysis_codes:
        sheet.append(_evolution_row(code, {
            window: volatility_contributions_by_window[window].get(code)
            for window in evolution_windows
        }))
    total_volatility_contributions = {
        window: sum(value for code, value in volatility_contributions_by_window[window].items()
                    if code in analysis_codes and value is not None)
        for window in evolution_windows
    }
    sheet.append(_evolution_row(
        "Total component contributions", total_volatility_contributions))
    portfolio_volatilities = {
        window: evolution_window_rows[window].get("Annualized volatility")
        if window in evolution_window_rows else None
        for window in evolution_windows
    }
    sheet.append(_evolution_row("Portfolio", portfolio_volatilities))
    sheet = workbook.create_sheet("Risk Windows")
    if risk_windows:
        sheet.append(list(risk_windows[0]))
        for row in risk_windows:
            sheet.append(list(row.values()))
    sheet = workbook.create_sheet("Return Contributions")
    if return_contributions:
        sheet.append(list(return_contributions[0]))
        for row in return_contributions:
            sheet.append(list(row.values()))
    sheet = workbook.create_sheet("Fee Waterfall")
    if fee_rows:
        sheet.append(list(fee_rows[0]))
        for row in fee_rows:
            sheet.append(list(row.values()))

    # Audit-ready equivalent of the ODS Prices sheet.  Each security keeps the
    # complete gross-to-net waterfall and its own net-NAV drawdown history.
    sheet = workbook.create_sheet("Prices audit")
    code_order = all_codes
    headers = ["Date"]
    suffixes = [
        "gross", "NAV before fees", "Net management fees",
        "Net manager performance fee", "Net AMC performance fee", "Fee HWM",
        "MDD running peak", "MDD drawdown", "MDD peak date",
    ]
    for code in code_order:
        headers.extend([f"{code}_{suffix}" for suffix in suffixes])
    sheet.append(headers)
    mdd_by_code = {}
    for code in code_order:
        running_peak = None
        peak_date = None
        series = {}
        for day in sorted(fee_by_code.get(code, {})):
            net_nav = float(fee_by_code[code][day]["Net AMC NAV"])
            if running_peak is None or net_nav >= running_peak:
                running_peak, peak_date = net_nav, day
            series[day] = (running_peak, net_nav /
                           running_peak - 1.0, peak_date)
        mdd_by_code[code] = series
    for day in sorted(dates):
        out = [day]
        for code in code_order:
            row = fee_by_code.get(code, {}).get(day)
            if row is None:
                out.extend([None] * len(suffixes))
                continue
            peak, drawdown, peak_day = mdd_by_code[code][day]
            out.extend([
                row["Gross price"], row["NAV before fees"], row["After management fee"],
                row["After manager performance fee"], row["Net AMC NAV"],
                row["AMC performance fee HWM"], peak, drawdown, peak_day,
            ])
        sheet.append(out)
    sheet = workbook.create_sheet("Portfolio NAV after Fees")
    if fee_nav_rows:
        sheet.append(list(fee_nav_rows[0]))
        for row in fee_nav_rows:
            sheet.append(list(row.values()))

    # Like the ODS Performance_Chart, compare the fee-adjusted portfolio NAV
    # against the benchmark and every underlying security.  Each line is
    # independently rebased to 100 on its first available date, so their
    # performance can be compared despite different starting price levels.
    sheet = workbook.create_sheet("Performance chart")
    nav_by_date = {row["Date"]: float(
        row["Estimated portfolio NAV after fees"]) for row in fee_nav_rows}
    security_nav_by_code = {
        code: {
            day: float(row["Net AMC NAV"])
            for day, row in fee_by_code.get(code, {}).items()
        }
        for code in code_order
    }
    benchmark_by_date = {row["Date"]: float(
        row["Rebased"]) for row in benchmark_rows}
    security_headers = [f"{code} rebased" for code in code_order]
    benchmark_header = (
        f"{benchmark_rows[0]['Benchmark']} rebased"
        if benchmark_rows else "Benchmark rebased"
    )
    sheet.append(["Date", "Portfolio rebased",
                 benchmark_header, *security_headers])
    start_nav = next(iter(nav_by_date.values()), None)
    security_start_nav = {
        code: next(iter(series.values()), None)
        for code, series in security_nav_by_code.items()
    }
    for day in sorted(nav_by_date):
        portfolio_rebased = (
            nav_by_date[day] / start_nav * 100.0) if start_nav else None
        security_rebased = [
            (series[day] / security_start_nav[code] * 100.0)
            if day in series and security_start_nav[code] else None
            for code, series in security_nav_by_code.items()
        ]
        sheet.append(
            [day, portfolio_rebased, benchmark_by_date.get(day), *security_rebased])
    if len(nav_by_date) > 1:
        chart = LineChart()
        chart.title = "Portfolio performance"
        chart.style = 13
        chart.y_axis.title = "Rebased NAV (start = 100)"
        chart.x_axis = DateAxis(crossAx=100)
        chart.x_axis.number_format = "mmm-yy"
        chart.x_axis.title = "Date"
        chart.height, chart.width = 12, 24
        data = Reference(sheet, min_col=2, max_col=sheet.max_column,
                         min_row=1, max_row=sheet.max_row)
        categories = Reference(
            sheet, min_col=1, min_row=2, max_row=sheet.max_row)
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(categories)
        sheet.add_chart(chart, "E2")
    sheet = workbook.create_sheet("Security Drawdowns")
    if security_drawdowns:
        sheet.append(list(security_drawdowns[0]))
        for row in security_drawdowns:
            sheet.append(list(row.values()))
    sheet = workbook.create_sheet("Portfolio Drawdown")
    if portfolio_drawdowns:
        sheet.append(list(portfolio_drawdowns[0]))
        for row in portfolio_drawdowns:
            sheet.append(list(row.values()))
    sheet = workbook.create_sheet("Benchmark")
    if benchmark_rows:
        sheet.append(list(benchmark_rows[0]))
        for row in benchmark_rows:
            sheet.append(list(row.values()))
    for ws in workbook.worksheets:
        ws.freeze_panes = "A2"
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="17365D")
    workbook.save(xlsx_path)

    return xlsx_path
