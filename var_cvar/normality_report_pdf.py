"""Create a Plotly/Kaleido normality-analysis PDF for a portfolio or security."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from var_cvar.report_exports import _report_data


CONFIDENCE_LEVEL = 0.99


def _normality_metrics(returns: pd.Series, trading_days: int = 252) -> list[tuple[str, str]]:
    """Calculate the Normal Comparison metrics used in the ODS worksheet."""
    series = pd.Series(returns, dtype=float).dropna()
    if len(series) < 2:
        raise RuntimeError("At least two daily return observations are required for normality analysis.")
    mean = float(series.mean())
    standard_deviation = float(series.std(ddof=1))
    if not np.isfinite(standard_deviation) or standard_deviation <= 0:
        raise RuntimeError("Normality analysis requires a return series with non-zero volatility.")
    alpha = 1.0 - CONFIDENCE_LEVEL
    z_score = NormalDist().inv_cdf(alpha)
    historical_threshold = float(series.quantile(alpha))
    historical_cvar = float(series[series <= historical_threshold].mean())
    normal_cvar = mean - standard_deviation * NormalDist().pdf(z_score) / alpha
    percent = lambda value: f"{value:.4%}"
    number = lambda value: f"{value:.4f}"
    return [
        ("Sample mean (daily)", percent(mean)),
        ("Sample mean (annual)", percent(mean * trading_days)),
        ("Sample SD (daily)", percent(standard_deviation)),
        ("Sample SD (annual)", percent(standard_deviation * np.sqrt(trading_days))),
        ("Skewness", number(float(series.skew()))),
        ("Excess kurtosis", number(float(series.kurt()))),
        ("VaR loss (1%) (Historical)", percent(-historical_threshold)),
        ("VaR loss (1%) (Normal)", percent(-(mean + z_score * standard_deviation))),
        ("CVaR loss (1%) (Historical)", percent(-historical_cvar)),
        ("CVaR loss (1%) (Normal)", percent(-normal_cvar)),
    ]


def generate_normality_report_pdf(
    portfolio_id: int,
    valuation_date: date,
    subject_code: str | None,
    output_path: Path,
) -> Path:
    """Write the ODS-style Normal Comparison report for one selected subject."""
    (
        portfolio_name, _metrics, positions, _stats, _correlations, _marginal_rows,
        _performance_rows, fee_rows, fee_nav_rows, _security_drawdowns,
        _portfolio_drawdowns, _risk_windows, _return_contributions, _benchmark_rows,
    ) = _report_data(portfolio_id, valuation_date)

    if subject_code:
        selected = next((row for row in positions if str(row["Code"]) == subject_code), None)
        if selected is None:
            raise RuntimeError("The selected security is not an active holding of this portfolio on the valuation date.")
        price_by_date = {
            row["Date"]: float(row["Net AMC NAV"])
            for row in fee_rows
            if str(row["Code"]) == subject_code
        }
        prices = pd.Series(price_by_date, dtype=float).sort_index()
        returns = np.log(prices / prices.shift(1)).dropna()
        subject_name = str(subject_code)
        return_label = "Daily log return"
    else:
        nav_by_date = {
            row["Date"]: float(row["Estimated portfolio NAV after fees"])
            for row in fee_nav_rows
        }
        nav = pd.Series(nav_by_date, dtype=float).sort_index()
        returns = np.log(nav / nav.shift(1)).dropna()
        subject_name = "Portfolio"
        return_label = "Daily return"

    metrics = _normality_metrics(returns)
    mean = float(returns.mean())
    standard_deviation = float(returns.std(ddof=1))
    standardized = (returns - mean) / standard_deviation
    # Match the ODS density calculation exactly: fixed 0.25-wide z-score bins
    # and density = count / (observations * bin width).  Joining the bin-centre
    # values gives the historical empirical-density curve without a bandwidth
    # choice or other smoothing parameter.
    bin_width = 0.25
    min_center = np.floor(float(standardized.min()) / bin_width) * bin_width
    max_center = np.ceil(float(standardized.max()) / bin_width) * bin_width
    bin_edges = np.arange(min_center - bin_width / 2, max_center + bin_width, bin_width)
    counts, bin_edges = np.histogram(standardized.to_numpy(), bins=bin_edges)
    empirical_x = (bin_edges[:-1] + bin_edges[1:]) / 2
    historical_density = counts / (len(standardized) * bin_width)
    curve_x = np.linspace(float(empirical_x[0]), float(empirical_x[-1]), 400)
    curve_y = np.exp(-(curve_x ** 2) / 2.0) / np.sqrt(2.0 * np.pi)

    figure = make_subplots(
        rows=1,
        cols=2,
        column_widths=[0.35, 0.65],
        horizontal_spacing=0.07,
        specs=[[{"type": "table"}, {"type": "xy"}]],
    )
    figure.add_trace(
        go.Table(
            header={"values": ["Measure", "Value"], "fill_color": "#17365D", "font": {"color": "white", "size": 12}, "align": ["left", "right"]},
            cells={"values": [[item[0] for item in metrics], [item[1] for item in metrics]], "fill_color": "#F7F9FC", "font": {"size": 11}, "align": ["left", "right"], "height": 31},
        ),
        row=1,
        col=1,
    )
    figure.add_trace(
        go.Scatter(
            x=empirical_x,
            y=historical_density,
            mode="lines",
            name="Historical density",
            line={"color": "#5B9BD5", "width": 2.5},
        ),
        row=1,
        col=2,
    )
    figure.add_trace(
        go.Scatter(
            x=curve_x,
            y=curve_y,
            mode="lines",
            name="Standard normal density",
            line={"color": "#C00000", "width": 2.5},
        ),
        row=1,
        col=2,
    )
    figure.update_xaxes(
        title_text=f"Standardized {return_label.lower()} (z-score)",
        showline=True,
        linecolor="#4A4A4A",
        mirror=True,
        showgrid=True,
        gridcolor="#E6E6E6",
        dtick=2,
        tickformat=".0f",
        row=1,
        col=2,
    )
    figure.update_yaxes(
        title_text="Probability density",
        showline=True,
        linecolor="#4A4A4A",
        mirror=True,
        showgrid=True,
        gridcolor="#E6E6E6",
        row=1,
        col=2,
    )
    figure.update_layout(
        title={"text": f"{portfolio_name} - Normality Analysis: {subject_name}", "x": 0.5},
        legend={"orientation": "h", "yanchor": "bottom", "y": -0.2, "xanchor": "center", "x": 0.69},
        margin={"l": 35, "r": 35, "t": 75, "b": 85},
        template="plotly_white",
        paper_bgcolor="white",
        plot_bgcolor="white",
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    figure.write_image(str(output_path), format="pdf", width=1400, height=800, scale=1)
    return output_path
