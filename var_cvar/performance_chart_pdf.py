"""Create a standalone Plotly/Kaleido PDF performance chart."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import plotly.graph_objects as go

from var_cvar.report_exports import _report_data


def _rebased(values: dict) -> tuple[list, list]:
    """Return a date-sorted series rebased to 100 at its first observation."""
    ordered = sorted(values.items())
    if not ordered:
        return [], []
    first_value = float(ordered[0][1])
    if not first_value:
        return [], []
    return [day for day, _ in ordered], [float(value) / first_value * 100.0 for _, value in ordered]


def generate_performance_chart_pdf(portfolio_id: int, valuation_date: date, output_path: Path) -> Path:
    """Write the portfolio, benchmark, and underlying performance chart to PDF.

    The securities use their final fee-adjusted NAVs, which is the same series
    used for portfolio analytics and the Performance chart worksheet.
    """
    (
        portfolio_name, _metrics, positions, _stats, _correlations, _marginal_rows,
        _performance_rows, fee_rows, fee_nav_rows, _security_drawdowns,
        _portfolio_drawdowns, _risk_windows, _return_contributions, benchmark_rows,
    ) = _report_data(portfolio_id, valuation_date)

    figure = go.Figure()
    portfolio_series = {
        row["Date"]: float(row["Estimated portfolio NAV after fees"])
        for row in fee_nav_rows
    }
    x_values, y_values = _rebased(portfolio_series)
    if not x_values:
        raise RuntimeError("No portfolio NAV history is available for the selected date.")
    figure.add_trace(go.Scatter(
        x=x_values, y=y_values, mode="lines", name="Portfolio",
        line={"color": "#17365D", "width": 3},
    ))

    if benchmark_rows:
        benchmark_series = {row["Date"]: float(row["Rebased"]) for row in benchmark_rows}
        x_values, y_values = _rebased(benchmark_series)
        if x_values:
            figure.add_trace(go.Scatter(
                x=x_values, y=y_values, mode="lines", name=str(benchmark_rows[0]["Benchmark"]),
                line={"color": "#666666", "width": 2, "dash": "dash"},
            ))

    fee_rows_by_code: dict[str, dict] = {}
    for row in fee_rows:
        fee_rows_by_code.setdefault(str(row["Code"]), {})[row["Date"]] = float(row["Net AMC NAV"])
    # Colour-blind-friendly, high-contrast palette.  Cash is deliberately
    # excluded: its constant value does not provide a useful comparison.
    palette = ["#E69F00", "#009E73", "#CC79A7", "#56B4E9", "#D55E00", "#7F3C8D"]
    security_index = 0
    for index, position in enumerate(positions):
        code = str(position["Code"])
        if code.upper().startswith("CASH_") or str(position.get("Asset class", "")).upper() == "CASH":
            continue
        x_values, y_values = _rebased(fee_rows_by_code.get(code, {}))
        if not x_values:
            continue
        figure.add_trace(go.Scatter(
            x=x_values, y=y_values, mode="lines", name=code,
            line={"color": palette[security_index % len(palette)], "width": 1.8},
        ))
        security_index += 1

    chart_start, chart_end = min(portfolio_series), max(portfolio_series)

    figure.update_layout(
        title={"text": f"{portfolio_name} - Performance chart", "x": 0.5},
        xaxis={
            "title": f"Date ({chart_start:%Y-%m-%d} to {chart_end:%Y-%m-%d})",
            "showgrid": True, "gridcolor": "#E6E6E6", "showline": True,
            "linecolor": "#4A4A4A", "linewidth": 1, "mirror": True,
            "dtick": "M6", "tickformat": "%Y-%m-%d", "tickangle": -35,
        },
        yaxis={
            "title": "Rebased NAV (start = 100)", "showgrid": True,
            "gridcolor": "#E6E6E6", "showline": True, "linecolor": "#4A4A4A",
            "linewidth": 1, "mirror": True,
        },
        legend={"orientation": "h", "yanchor": "bottom", "y": -0.22, "xanchor": "center", "x": 0.5},
        margin={"l": 75, "r": 35, "t": 75, "b": 105},
        template="plotly_white",
        paper_bgcolor="white",
        plot_bgcolor="white",
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    figure.write_image(str(output_path), format="pdf", width=1400, height=800, scale=1)
    return output_path
