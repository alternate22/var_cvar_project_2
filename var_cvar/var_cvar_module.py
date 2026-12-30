import logging

import numpy as np
import pandas as pd
import scipy as ss
from scipy.stats import norm

from var_cvar.common import common_variables
from var_cvar.database import get_portfolio_price_history, write_statistics
from var_cvar.report_exports import fee_adjusted_history

logger = logging.getLogger(__name__)


def calculate_log_returns(prices_df):
    log_returns_df = np.log(prices_df / prices_df.shift(1))
    logger.info("Log Returns (Head):\n%s", log_returns_df.head())
    return log_returns_df.dropna()


def calculate_portfolio_returns(net_portfolio_nav):
    """Use log returns of the aggregate NAV after all applicable fees."""
    portfolio_returns = np.log(net_portfolio_nav / net_portfolio_nav.shift(1)).dropna()
    logger.info("Net portfolio returns (Head):\n%s", portfolio_returns.head())
    logger.info("Net portfolio returns (Tail):\n%s", portfolio_returns.tail())
    return portfolio_returns


def calculate_portfolio_stats(portfolio_returns):
    mean = portfolio_returns.mean()
    # Excel/LibreOffice STDEV.S used in the source workbook is the sample standard deviation.
    sd = portfolio_returns.std(ddof=1)
    skewness = ss.stats.skew(portfolio_returns, bias=False)
    kurtosis = ss.stats.kurtosis(portfolio_returns, bias=False)
    return mean, sd, skewness, kurtosis


def calculate_var_cvar(mean, sd, skewness, kurtosis, current_conf_level):
    alpha = 1 - current_conf_level
    z = norm.ppf(alpha)
    Z = norm.pdf(z) / alpha

    var = (mean + (sd * z)) * -1
    cvar = (mean - (sd * Z)) * -1

    z_cf = z + (skewness / 6) * (z**2 - 1) + (kurtosis / 24) * (z**3 - 3 * z) - (skewness**2 / 36) * (
        2 * z**3 - 5 * z
    )

    var_cf = (mean + (sd * z_cf)) * -1

    Z_cf = Z * (
        1
        + z * (skewness / 6)
        + (1 - (2 * z**2)) * (skewness**2 / 36)
        + (z**2 - 1) * (kurtosis / 24)
    )
    cvar_cf = (mean - (sd * Z_cf)) * -1

    return var, cvar, var_cf, cvar_cf, z, Z, z_cf, Z_cf


def print_results(mean, sd, skewness, kurtosis, var, cvar, var_cf, cvar_cf, current_conf_level, z, Z, z_cf, Z_cf):
    logger.info("\n--- Portfolio Statistics ---")
    logger.info(f"Mean Return:        {mean:.8f}")
    logger.info(f"Standard Deviation: {sd:.8f}")
    logger.info(f"Skewness:           {skewness:.8f}")
    logger.info(f"Kurtosis (Excess):  {kurtosis:.8f}")

    logger.info("\n--- Risk Measures ---")
    logger.info(f"Confidence Level:   {current_conf_level:.2f}")
    logger.info(f"z (Normal):         {z:.8f}")
    logger.info(f"Z (Normal):         {Z:.8f}")
    logger.info(f"Parametric VaR:     {var:.8f}")
    logger.info(f"Parametric CVaR:    {cvar:.8f}")
    logger.info(f"z (CF Adj.):        {z_cf:.8f}")
    logger.info(f"Z (CF Adj.):        {Z_cf:.8f}")
    logger.info(f"VaR (Cornish-Fisher): {var_cf:.8f}")
    logger.info(f"CVaR (Cornish-Fisher):{cvar_cf:.8f}")


def export_results(**kwargs):
    write_statistics(
        {
            "mean": kwargs["mean"],
            "sd": kwargs["sd"],
            "skewness": kwargs["skewness"],
            "kurtosis": kwargs["kurtosis"],
            "conf_level": kwargs["conf_level"],
            "var": kwargs["var"],
            "cvar": kwargs["cvar"],
            "var_cf": kwargs["var_cf"],
            "cvar_cf": kwargs["cvar_cf"],
            "maximum_drawdown": kwargs.get("maximum_drawdown"),
        },
        valuation_date=kwargs.get("valuation_date"),
    )


def main(prices_df: pd.DataFrame | None = None):
    logger.info("--- var_cvar.main() Started ---")

    common_data = common_variables()
    local_confidence_level = common_data["confidence_level"]
    if prices_df is None:
        prices_df = get_portfolio_price_history(
            int(common_data["portfolio_id"]), common_data["valuation_date"], include_benchmark=True
        ).tail(int(common_data["rows_to_keep"]))
    prices_df = prices_df.copy()
    logger.info("Database price history (Head):\n%s", prices_df.head())
    logger.info("Database price history (Tail):\n%s", prices_df.tail())
    net_prices, net_portfolio_nav, _ = fee_adjusted_history(
        int(common_data["portfolio_id"]), common_data["valuation_date"], prices_df
    )
    log_returns_cleaned = calculate_log_returns(net_prices)
    logger.info("Final net NAV prices (Tail):\n%s", net_prices.tail())
    portfolio_returns = calculate_portfolio_returns(net_portfolio_nav)
    mean, sd, skewness, kurtosis = calculate_portfolio_stats(portfolio_returns)
    maximum_drawdown = float((net_portfolio_nav / net_portfolio_nav.cummax() - 1).min()) if len(net_portfolio_nav) else 0.0

    var, cvar, var_cf, cvar_cf, z, Z, z_cf, Z_cf = calculate_var_cvar(
        mean, sd, skewness, kurtosis, local_confidence_level
    )

    print_results(mean, sd, skewness, kurtosis, var, cvar, var_cf, cvar_cf, local_confidence_level, z, Z, z_cf, Z_cf)

    export_results(
        mean=mean,
        sd=sd,
        skewness=skewness,
        kurtosis=kurtosis,
        var=var,
        cvar=cvar,
        var_cf=var_cf,
        cvar_cf=cvar_cf,
        maximum_drawdown=maximum_drawdown,
        conf_level=local_confidence_level,
        valuation_date=common_data.get("valuation_date"),
    )
    logger.info("--- var_cvar.main() Completed ---")


if __name__ == "__main__":
    main()
