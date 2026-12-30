"""Create the concise Portfolio VaR / CVaR / Cornish-Fisher PDF report."""

import logging
import os
import pandas as pd

from var_cvar.common import common_variables
from var_cvar.database import get_connection
from var_cvar.report_exports import _report_data

logger = logging.getLogger(__name__)


def _header_inputs(portfolio_id, valuation_date):
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT c.name AS currency, COALESCE(cb.amount,0) AS cash_amount,
                      COALESCE(v.estimated_portfolio_value_pc_a,v.position_value_pc_c) AS total_value,
                      (SELECT value_numeric FROM system_parameter_values WHERE parameter_code='TRADING_DAYS_PER_YEAR' AND effective_from<=%s ORDER BY effective_from DESC LIMIT 1) AS trading_days,
                      (SELECT value_numeric FROM currency_parameter_values WHERE currency_id=p.currency_id AND parameter_code='RISK_FREE_RATE' AND effective_from<=%s ORDER BY effective_from DESC LIMIT 1) AS risk_free_rate
               FROM portfolios p JOIN currencies c ON c.id=p.currency_id
               JOIN portfolio_data_valuation_date v ON v.portfolio_id=p.id AND v.valuation_date=%s
               LEFT JOIN LATERAL (
                 SELECT amount FROM portfolio_cash_balances
                 WHERE portfolio_id=p.id AND date<=v.valuation_date
                 ORDER BY date DESC LIMIT 1
               ) cb ON TRUE
               WHERE p.id=%s ORDER BY v.id DESC LIMIT 1""",
            (valuation_date, valuation_date, valuation_date, portfolio_id),
        )
        return cur.fetchone()


def main():
    common = common_variables()
    portfolio_id, valuation_date = int(common["portfolio_id"]), common["valuation_date"]
    transitory_dir = common.get("transitory_dir", os.path.dirname(os.path.abspath(__file__)))
    output_file = os.path.join(transitory_dir, "risk_report.pdf")
    (portfolio_name, _metrics, _positions, _stats, _correlations, _marginal,
     _performance, _fee_rows, _fee_nav_rows, _security_drawdowns,
     _portfolio_drawdowns, risk_windows, _contributions, _benchmark_rows) = _report_data(
         portfolio_id, valuation_date)
    inputs = _header_inputs(portfolio_id, valuation_date)
    ccy = inputs["currency"]
    header = pd.DataFrame([
        ("Valuation date", valuation_date.isoformat()), ("Trading days per year", inputs["trading_days"]),
        ("Currency", ccy), ("Risk-free rate", f"{float(inputs['risk_free_rate'] or 0):.2%}"),
        (f"Total portfolio value ({ccy})", f"{float(inputs['total_value'] or 0):,.2f}"),
        (f"Cash position ({ccy})", f"{float(inputs['cash_amount'] or 0):,.2f}"),
    ], columns=["Portfolio information", "Value"])
    horizon_columns = [row["Window"] for row in risk_windows]
    def by_window(label, key, percent=False):
        return [label, *[(f"{float(row.get(key) or 0):.3%}" if percent else f"{float(row.get(key) or 0):.4f}") for row in risk_windows]]
    statistics = pd.DataFrame([
        by_window("Daily mean return", "Mean daily return", True),
        by_window("Daily standard deviation", "Daily volatility", True),
        by_window("Skewness", "Skewness"),
        by_window("Excess kurtosis", "Excess kurtosis"),
        by_window("Maximum drawdown", "Maximum drawdown", True),
    ], columns=["Portfolio statistics", *horizon_columns])
    risk = pd.DataFrame([
        by_window("VaR", "VaR", True), by_window("CVaR", "CVaR", True),
        by_window("VaR Cornish-Fisher", "VaR Cornish-Fisher", True),
        by_window("CVaR Cornish-Fisher", "CVaR Cornish-Fisher", True),
    ], columns=["Risk measures", *horizon_columns])
    logo = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flask_frontend", "static", "images", "highbreed_logo.jpg")
    html = f"""<!doctype html><html><head><meta charset='utf-8'><style>
body{{font-family:Arial,sans-serif;color:#102a43;font-size:10pt}}h1,h2{{color:#003773}}h2{{font-size:13pt;margin-top:18px}}img{{height:42px;float:right}}table{{border-collapse:collapse;width:100%;margin-bottom:12px}}th{{background:#003773;color:white;text-align:left}}td,th{{border:1px solid #b8c5d1;padding:6px}}td:last-child{{text-align:right}}
</style></head><body><img src='file://{logo}'><h1>{portfolio_name} — Risk Report</h1>
<h2>Portfolio information</h2>{header.to_html(index=False,escape=True)}
<h2>Portfolio statistics</h2>{statistics.to_html(index=False,escape=True)}
<h2>Risk measures</h2>{risk.to_html(index=False,escape=True)}
<p><strong>Legend</strong><br>VaR — Value at Risk<br>CVaR — Conditional VaR<br>CF — Cornish-Fisher</p></body></html>"""
    try:
        from weasyprint import HTML
        HTML(string=html, base_url=f"file://{os.path.dirname(os.path.abspath(__file__))}/").write_pdf(output_file)
    except (ImportError, OSError) as exc:
        raise RuntimeError("PDF generation requires WeasyPrint and its native libraries.") from exc
    logger.info("Risk report successfully generated: %s", output_file)


if __name__ == "__main__":
    main()
