import os
import logging
from datetime import date
from pathlib import Path

from var_cvar.common import common_variables
from var_cvar.data_quality import validate_or_fill_prices
from var_cvar import report_exports
from var_cvar import var_cvar_module
from var_cvar import var_pdf_report
from var_cvar import yahoo_import
from var_cvar.database import build_report_frames, get_portfolio_price_history, selection_scope

logger = logging.getLogger(__name__)


def _sanitize_filename(name: str) -> str:
    out = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in name.strip())
    return out.strip("_") or "portfolio"


def run_analytics_for_selection(
    portfolio_id: int, valuation_date: date, portfolio_name: str, missing_price_action: str = "abort"
) -> str:
    script_dir = Path(__file__).resolve().parent.parent
    transitory_dir = script_dir / "transitory"
    transitory_dir.mkdir(exist_ok=True)

    logger.info("Starting analytics for portfolio_id=%s, valuation_date=%s", portfolio_id, valuation_date.isoformat())
    with selection_scope(portfolio_id=portfolio_id, valuation_date=valuation_date):
        logger.info("--- Running yahoo_import.main (provider prices and assigned benchmark) ---")
        yahoo_import.main()
        logger.info("--- yahoo_import.main Completed ---")
        common_data = common_variables(require_prices=False)
        prices = get_portfolio_price_history(
            portfolio_id, valuation_date, include_benchmark=True
        ).tail(int(common_data["rows_to_keep"]))
        prices, issues = validate_or_fill_prices(prices, action=missing_price_action)
        if issues:
            logger.warning("Applied prior-price fallback to %s short price-data gap(s).", len(issues))

        logger.info("--- Running var_cvar_module.main from in-memory PostgreSQL history ---")
        var_cvar_module.main(prices)
        # Refresh the stored portfolio value from net prices after the fee
        # waterfall so the risk report header uses the same valuation basis.
        build_report_frames()
        logger.info("--- var_cvar_module.main Completed ---")
        logger.info("--- Running var_pdf_report.main ---")
        var_pdf_report.main()
        logger.info("--- var_pdf_report.main Completed ---")

    generated_pdf = transitory_dir / "risk_report.pdf"
    reports_dir = script_dir / "risk_reports"
    reports_dir.mkdir(exist_ok=True)

    out_name = f"risk_report_{_sanitize_filename(portfolio_name)}_{valuation_date.isoformat()}.pdf"
    target = reports_dir / out_name
    target.write_bytes(generated_pdf.read_bytes())
    report_exports.export_reports(
        portfolio_id,
        valuation_date,
        reports_dir,
        f"detailed_analytics_{_sanitize_filename(portfolio_name)}_{valuation_date.isoformat()}",
    )
    logger.info("Analytics completed. Report copied to %s", target.name)
    return str(target)
