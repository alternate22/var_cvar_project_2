"""Price-history completeness checks used before portfolio analytics."""

from __future__ import annotations

from pathlib import Path

import pandas as pd


class PriceDataQualityError(RuntimeError):
    """Raised when a price history cannot safely be used for analytics."""


def _missing_runs(series: pd.Series) -> list[tuple[pd.Timestamp, pd.Timestamp, int]]:
    runs = []
    start = None
    length = 0
    for index, missing in series.isna().items():
        if missing:
            if start is None:
                start = index
            length += 1
        elif start is not None:
            runs.append((start, previous, length))
            start = None
            length = 0
        previous = index
    if start is not None:
        runs.append((start, previous, length))
    return runs


def inspect_price_history(prices: pd.DataFrame, max_consecutive_missing: int = 2) -> list[dict]:
    """Return missing-observation runs for each price series."""
    issues = []
    for code in prices.columns:
        for start, end, length in _missing_runs(prices[code]):
            issues.append(
                {
                    "code": str(code),
                    "start": pd.Timestamp(start).date().isoformat(),
                    "end": pd.Timestamp(end).date().isoformat(),
                    "count": length,
                    "fallback_allowed": start != prices.index[0] and length <= max_consecutive_missing,
                }
            )
    return issues


def validate_or_fill_prices(
    prices: pd.DataFrame, action: str = "abort", max_consecutive_missing: int = 2
) -> tuple[pd.DataFrame, list[dict]]:
    """Abort on missing prices, or fill prior values only for safe short gaps."""
    if prices.empty:
        raise PriceDataQualityError("The price history is empty.")
    if not prices.index.is_monotonic_increasing:
        prices = prices.sort_index()
    issues = inspect_price_history(prices, max_consecutive_missing=max_consecutive_missing)
    if not issues:
        return prices, issues

    summary = "; ".join(
        f"{item['code']} ({item['start']} to {item['end']}: {item['count']} date(s))"
        for item in issues
    )
    unsafe = [item for item in issues if not item["fallback_allowed"]]
    if unsafe:
        raise PriceDataQualityError(
            "Price history has a gap that cannot use the prior-value fallback "
            f"(maximum {max_consecutive_missing} consecutive dates): {summary}. Repair the price series and run again."
        )
    if action != "prior_value":
        raise PriceDataQualityError(
            "Price history has missing observations: " + summary + ". "
            "Choose 'Use prior price for short gaps' to continue, or repair the price series."
        )
    filled = prices.ffill(limit=max_consecutive_missing)
    if filled.isna().values.any():
        raise PriceDataQualityError(
            "The prior-value fallback could not fill every missing price. Repair the price series and run again."
        )
    return filled, issues


def validate_price_csv(path: Path, action: str = "abort") -> list[dict]:
    """Validate the run's price CSV and persist permitted temporary fallback values."""
    prices = pd.read_csv(path, index_col="Date", parse_dates=True)
    filled, issues = validate_or_fill_prices(prices, action=action)
    if issues and action == "prior_value":
        filled.to_csv(path, index_label="Date")
    return issues
