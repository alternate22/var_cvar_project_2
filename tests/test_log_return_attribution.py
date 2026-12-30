import unittest

import numpy as np
import pandas as pd

from var_cvar.analytics_metrics import (
    dynamic_return_contributions,
    excluded_portfolio_log_returns,
    portfolio_nav_from_units,
)


class LogReturnAttributionTests(unittest.TestCase):
    def setUp(self):
        self.prices = pd.DataFrame(
            {"a": [100.0, 130.0, 115.0, 130.0],
             "b": [100.0, 70.0, 100.0, 90.0]},
            index=pd.date_range("2026-01-01", periods=4),
        )
        self.positions = [
            {"code": "a", "nbr_lots": 1.0, "long_short": 1},
            {"code": "b", "nbr_lots": 1.0, "long_short": 1},
        ]

    def test_exact_return_and_volatility_reconciliation(self):
        nav = portfolio_nav_from_units(self.prices, {"a": 1, "b": 1}, 100)
        returns = np.log(nav / nav.shift()).dropna()
        contributions = dynamic_return_contributions(
            self.prices, self.positions, 100).dropna()
        np.testing.assert_allclose(contributions.sum(axis=1), returns, atol=1e-14)
        # A zero portfolio return from offsetting holdings must not erase either P&L.
        np.testing.assert_allclose(contributions.iloc[0], [0.1, -0.1])
        volatility_components = contributions.apply(
            lambda c: c.cov(returns) / returns.std())
        self.assertAlmostEqual(volatility_components.sum(), returns.std(), places=13)

    def test_cash_balance_change_is_explicit(self):
        cash = pd.Series([100.0, 120.0, 90.0, 100.0], index=self.prices.index)
        nav = portfolio_nav_from_units(self.prices, {"a": 1, "b": 1}, cash)
        returns = np.log(nav / nav.shift()).dropna()
        contributions = dynamic_return_contributions(
            self.prices, self.positions, cash).dropna()
        self.assertIn("Cash balance change", contributions.columns)
        np.testing.assert_allclose(contributions.sum(axis=1), returns, atol=1e-14)

    def test_exclusion_uses_counterfactual_nav(self):
        nav = portfolio_nav_from_units(self.prices, {"a": 1, "b": 1}, 100)
        excluded = excluded_portfolio_log_returns(
            self.prices, self.positions, 100).dropna()
        for code in self.prices:
            expected = np.log((nav - self.prices[code].diff()) / nav.shift()).dropna()
            np.testing.assert_allclose(excluded[code], expected, atol=1e-14)

    def test_signed_short_position(self):
        positions = [self.positions[0], {**self.positions[1], "long_short": 0}]
        nav = portfolio_nav_from_units(self.prices, {"a": 1, "b": -1}, 300)
        returns = np.log(nav / nav.shift()).dropna()
        contributions = dynamic_return_contributions(
            self.prices, positions, 300).dropna()
        np.testing.assert_allclose(contributions.sum(axis=1), returns, atol=1e-14)


if __name__ == "__main__":
    unittest.main()
