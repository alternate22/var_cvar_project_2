"""Reusable portfolio analytics derived from raw prices and dated master data."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy.stats import norm, skew, kurtosis


def drawdown_history(values: pd.Series, value_label: str) -> pd.DataFrame:
    """Return the complete running-peak/drawdown history for a NAV series."""
    clean = values.dropna().astype(float)
    if clean.empty:
        return pd.DataFrame(columns=[value_label, "Running peak", "Drawdown", "Peak date"])
    peak = clean.cummax()
    peak_date = pd.Series(clean.index.where(clean.eq(peak)), index=clean.index).ffill()
    return pd.DataFrame({
        value_label: clean,
        "Running peak": peak,
        "Drawdown": clean / peak - 1.0,
        "Peak date": pd.to_datetime(peak_date).dt.date,
    })


def _var_cvar(mean: float, sd: float, skewness: float, excess_kurtosis: float, confidence: float):
    alpha = 1.0 - confidence
    z = norm.ppf(alpha)
    z_tail = norm.pdf(z) / alpha
    var = -(mean + sd * z)
    cvar = -(mean - sd * z_tail)
    z_cf = z + (skewness / 6.0) * (z**2 - 1.0) + (excess_kurtosis / 24.0) * (z**3 - 3.0 * z) - (
        skewness**2 / 36.0
    ) * (2.0 * z**3 - 5.0 * z)
    z_tail_cf = z_tail * (
        1.0 + z * skewness / 6.0 + (1.0 - 2.0 * z**2) * skewness**2 / 36.0 + (z**2 - 1.0) * excess_kurtosis / 24.0
    )
    return var, cvar, -(mean + sd * z_cf), -(mean - sd * z_tail_cf)


def risk_window_metrics(
    portfolio_returns: pd.Series,
    trading_days: int,
    confidence: float,
    annual_risk_free_rate: float | None,
    drawdown_values: pd.Series,
    benchmark_log_returns: pd.Series | None = None,
) -> dict[str, float | int | None]:
    """Calculate the ODS portfolio-window statistics from a daily return series."""
    series = portfolio_returns.dropna().astype(float)
    if len(series) < 2:
        return {"Observations": int(len(series))}
    mean = float(series.mean())
    sd = float(series.std(ddof=1))
    skewness = float(skew(series, bias=False))
    excess_kurtosis = float(kurtosis(series, bias=False))
    var, cvar, var_cf, cvar_cf = _var_cvar(mean, sd, skewness, excess_kurtosis, confidence)
    annual_mean = mean * trading_days
    annual_sd = sd * math.sqrt(trading_days)
    downside = series[series < 0]
    downside_sd = float(math.sqrt((downside.pow(2).sum() / len(series)) * trading_days)) if len(series) else math.nan
    window_nav = drawdown_values.dropna()
    mdd = float((window_nav / window_nav.cummax() - 1.0).min()) if not window_nav.empty else math.nan
    metrics: dict[str, float | int | None] = {
        "Observations": int(len(series)),
        "Mean daily return": mean,
        "Daily volatility": sd,
        "Skewness": skewness,
        "Excess kurtosis": excess_kurtosis,
        "VaR": var,
        "CVaR": cvar,
        "VaR Cornish-Fisher": var_cf,
        "CVaR Cornish-Fisher": cvar_cf,
        "Annualized mean": annual_mean,
        "Annualized volatility": annual_sd,
        "Downside volatility": downside_sd,
        "Maximum drawdown": mdd,
        "Sharpe ratio": ((annual_mean - annual_risk_free_rate) / annual_sd)
        if annual_risk_free_rate is not None and annual_sd else None,
        "Sortino ratio": (annual_mean / downside_sd) if downside_sd else None,
        "Calmar ratio": (annual_mean / -mdd) if mdd and mdd < 0 else None,
        "Tracking error daily": None,
        "Tracking error annualized": None,
        "Beta": None,
    }
    if benchmark_log_returns is not None:
        joined = pd.concat([series.rename("portfolio"), benchmark_log_returns.rename("benchmark")], axis=1).dropna()
        if len(joined) >= 2:
            differences = joined["portfolio"] - joined["benchmark"]
            tracking_error = float(math.sqrt(differences.pow(2).sum() / (len(differences) - 1)))
            benchmark_variance = float(joined["benchmark"].var(ddof=0))
            metrics["Tracking error daily"] = tracking_error
            metrics["Tracking error annualized"] = tracking_error * math.sqrt(trading_days)
            metrics["Beta"] = float(joined["portfolio"].cov(joined["benchmark"], ddof=0) / benchmark_variance) if benchmark_variance else None
    return metrics


def _simple_return_components(
    net_prices: pd.DataFrame,
    positions: list[dict],
    liquidity: float | pd.Series = 0.0,
) -> tuple[pd.DataFrame, pd.Series]:
    """Signed daily value changes divided by the opening aggregate NAV."""
    quantities = pd.Series(
        {p["code"]: float(p["nbr_lots"]) * (1.0 if int(p["long_short"]) else -1.0) for p in positions},
        dtype=float,
    ).reindex(net_prices.columns).fillna(0.0)
    values = net_prices.multiply(quantities, axis=1)
    cash = (liquidity.reindex(net_prices.index).astype(float)
            if isinstance(liquidity, pd.Series)
            else pd.Series(float(liquidity), index=net_prices.index))
    nav = values.sum(axis=1, min_count=len(values.columns)).add(cash)
    if nav.dropna().le(0).any():
        raise ValueError("Log-return attribution requires positive portfolio NAV.")
    components = values.diff().div(nav.shift(1), axis=0)
    if cash.diff().dropna().ne(0).any():
        # A balance change is a NAV movement, not necessarily investment income.
        components["Cash balance change"] = cash.diff().div(nav.shift(1))
    return components, nav


def dynamic_return_contributions(
    net_prices: pd.DataFrame,
    positions: list[dict],
    liquidity: float | pd.Series = 0.0,
) -> pd.DataFrame:
    """Allocate the exact portfolio log return in proportion to NAV changes.

    With simple contributions c_i and R = sum(c_i), the allocated log
    contribution is c_i * log(1+R)/R, with continuous limit 1 at R=0.
    This is the integral of each component along the common return path,
    not a weighted sum of individual log returns.
    """
    components, nav = _simple_return_components(net_prices, positions, liquidity)
    log_return = np.log(nav / nav.shift(1))
    total = components.sum(axis=1, min_count=len(components.columns))
    # log1p avoids loss of precision near zero, including exact cancellation.
    factor = pd.Series(1.0, index=total.index)
    nonzero = total.notna() & total.ne(0)
    factor.loc[nonzero] = np.log1p(total.loc[nonzero]) / total.loc[nonzero]
    return components.mul(factor.where(log_return.notna()), axis=0)


def excluded_portfolio_log_returns(
    net_prices: pd.DataFrame,
    positions: list[dict],
    liquidity: float | pd.Series = 0.0,
) -> pd.DataFrame:
    """Daily counterfactual log returns with each holding's P&L removed.

    Keep the opening NAV unchanged (replace the excluded holding with cash
    for that day's return); do not subtract a weighted individual log return.
    """
    components, _ = _simple_return_components(net_prices, positions, liquidity)
    total = components.sum(axis=1, min_count=len(components.columns))
    remaining = components.rsub(total, axis=0)
    if remaining.le(-1).any().any():
        raise ValueError("Excluded-position log return requires positive ending NAV.")
    return np.log1p(remaining)


def portfolio_nav_from_units(
    net_prices: pd.DataFrame,
    units_by_code: dict[str, float],
    liquidity: float | pd.Series = 0.0,
) -> pd.Series:
    """Value market-priced units plus a direct base-currency cash amount."""
    units = pd.Series(units_by_code, dtype=float).reindex(net_prices.columns).fillna(0.0)
    if isinstance(liquidity, pd.Series):
        cash_value = liquidity.reindex(net_prices.index).fillna(0.0).astype(float)
    else:
        cash_value = float(liquidity)
    return net_prices.multiply(units, axis=1).sum(axis=1).add(cash_value).rename("Portfolio NAV")


def virtual_units_from_target_capital(net_prices: pd.DataFrame, start_date, target_capital_by_code: dict[str, float]) -> dict[str, float]:
    """Derive horizon-specific units from target capital and start-date net NAVs."""
    prices = net_prices.loc[start_date]
    units = {}
    for code, target_capital in target_capital_by_code.items():
        price = float(prices.get(code, 0.0))
        if target_capital and price <= 0:
            raise RuntimeError(f"Cannot derive virtual units for {code}: missing or non-positive start-date net NAV.")
        units[code] = float(target_capital) / price if target_capital else 0.0
    return units


def window_definitions(total_observations: int, observations_6m: int, observations_1y: int, observations_2y: int):
    return [
        ("All observations", total_observations),
        ("2Y", observations_2y),
        ("1Y", observations_1y),
        ("6M", observations_6m),
    ]
