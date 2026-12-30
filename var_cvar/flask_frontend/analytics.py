from pathlib import Path
from datetime import date
import contextlib
import io
import logging
import re
import sys
import threading
import time
import traceback

from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, send_file, url_for

from .auth import admin_required, login_required, user_can_access_portfolio
from .db_access import get_db_cursor
from .pipeline import run_analytics_for_selection, _sanitize_filename
from var_cvar.performance_chart_pdf import generate_performance_chart_pdf
from var_cvar.normality_report_pdf import generate_normality_report_pdf

bp = Blueprint("analytics", __name__, url_prefix="/analytics")
_LAST_RUN_STATE: dict[int, dict] = {}
_LAST_RUN_STATE_LOCK = threading.Lock()


def _can_access_report(name: str) -> bool:
    if g.user["role"] == "admin":
        return True
    with get_db_cursor() as (_, cur):
        cur.execute(
            """
            SELECT p.portfolio_name
            FROM portfolios p
            JOIN portfolios_users pu ON pu.portfolio_id = p.id
            WHERE pu.user_id = %s
            """,
            (int(g.user["id"]),),
        )
        names = {_sanitize_filename(str(r["portfolio_name"])) for r in cur.fetchall()}
    return any(
        re.fullmatch(
            rf"(?:risk_report|detailed_analytics|performance_chart|normality_analysis)_{re.escape(name_part)}(?:_[A-Za-z0-9_-]+)?_\d{{4}}-\d{{2}}-\d{{2}}\.(?:pdf|xlsx)",
            name,
        )
        for name_part in names
    )


def _run_with_log_capture(func, *args, **kwargs):
    stream = io.StringIO()
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    root_logger = logging.getLogger()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(
        logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    )

    # Attach capture handler to root + all existing named loggers, including
    # loggers that do not propagate to root.
    attached = []
    previous_levels = {}
    previous_level = root_logger.level
    all_loggers = [root_logger]
    for logger_obj in logging.Logger.manager.loggerDict.values():
        if isinstance(logger_obj, logging.Logger):
            all_loggers.append(logger_obj)

    for logger_obj in all_loggers:
        previous_levels[id(logger_obj)] = logger_obj.level
        logger_obj.addHandler(handler)
        attached.append(logger_obj)
        if logger_obj.level > logging.INFO:
            logger_obj.setLevel(logging.INFO)

    class _TeeOut:
        def write(self, data):
            original_stdout.write(data)
            stream.write(data)
            return len(data)

        def flush(self):
            original_stdout.flush()
            stream.flush()

    class _TeeErr:
        def write(self, data):
            original_stderr.write(data)
            stream.write(data)
            return len(data)

        def flush(self):
            original_stderr.flush()
            stream.flush()

    tee_out = _TeeOut()
    tee_err = _TeeErr()

    try:
        with contextlib.redirect_stdout(tee_out), contextlib.redirect_stderr(tee_err):
            result = func(*args, **kwargs)
        return result, stream.getvalue(), None
    except (Exception, SystemExit) as exc:
        stream.write("\n--- ERROR ---\n")
        stream.write("".join(traceback.format_exception(exc)))
        return None, stream.getvalue(), exc
    finally:
        for logger_obj in attached:
            try:
                logger_obj.removeHandler(handler)
            except Exception:
                pass
            try:
                logger_obj.setLevel(previous_levels.get(id(logger_obj), logger_obj.level))
            except Exception:
                pass
        root_logger.setLevel(previous_level)


def _summarize_execution_log(raw_log: str) -> str:
    if not raw_log:
        return ""

    keep = []
    for line in raw_log.splitlines():
        text = line.strip()
        if not text:
            continue
        if "--- Running " in text:
            keep.append(text)
            continue
        if text.endswith("Completed ---"):
            keep.append(text)
            continue
        if "Starting analytics for portfolio_id=" in text:
            keep.append(text)
            continue
        if "Analytics completed. Report copied to " in text:
            keep.append(text)
            continue
        if " - ERROR - " in text or " - CRITICAL - " in text:
            keep.append(text)
            continue
        if text.startswith("--- ERROR ---"):
            keep.append(text)
            continue
        if text.startswith("Traceback (most recent call last):"):
            keep.append(text)
            continue
        if text.endswith("Error") or "Error:" in text or "Exception:" in text:
            keep.append(text)
            continue

    # Remove immediate duplicates to keep the summary clean.
    deduped = []
    for item in keep:
        if not deduped or deduped[-1] != item:
            deduped.append(item)
    return "\n".join(deduped)


def _get_run_state(user_id: int) -> dict:
    with _LAST_RUN_STATE_LOCK:
        return dict(_LAST_RUN_STATE.get(user_id, {}))


def _set_run_state(user_id: int, state: dict) -> None:
    with _LAST_RUN_STATE_LOCK:
        _LAST_RUN_STATE[user_id] = dict(state)


def _render_run_page(
    *,
    portfolios,
    execution_log: str,
    generated_report,
    selected_portfolio_id,
    selected_valuation_date: str,
    run_attempted: bool,
    run_status: str,
):
    return render_template(
        "analytics_run.html",
        portfolios=portfolios,
        execution_log=execution_log,
        generated_report=generated_report,
        selected_portfolio_id=selected_portfolio_id,
        selected_valuation_date=selected_valuation_date,
        run_attempted=run_attempted,
        run_status=run_status,
    )


def _render_run_failure(
    *,
    portfolios,
    generated_report,
    selected_portfolio_id,
    selected_valuation_date: str,
    flash_message: str,
    log_message: str,
):
    flash(flash_message, "error")
    return _render_run_page(
        portfolios=portfolios,
        execution_log=log_message,
        generated_report=generated_report,
        selected_portfolio_id=selected_portfolio_id,
        selected_valuation_date=selected_valuation_date,
        run_attempted=True,
        run_status="failed",
    )


def _run_analytics_background(
    user_id: int, portfolio_id: int, valuation_date: date, portfolio_name: str, missing_price_action: str
) -> None:
    initial_state = _get_run_state(user_id)
    pdf_path, execution_log, error = _run_with_log_capture(
        run_analytics_for_selection,
        portfolio_id,
        valuation_date,
        portfolio_name,
        missing_price_action,
    )
    summary_log = _summarize_execution_log(execution_log)
    if not summary_log.strip():
        summary_log = "Run finished, but no step/error summary lines were captured."

    final_state = {
        "execution_log": summary_log,
        "generated_report": Path(pdf_path).name if not error and pdf_path else None,
        "selected_portfolio_id": portfolio_id,
        "selected_valuation_date": valuation_date.isoformat(),
        "run_attempted": True,
        "run_status": "failed" if error else "success",
        "run_started_ts": initial_state.get("run_started_ts"),
        "run_finished_ts": time.time(),
    }
    _set_run_state(user_id, final_state)


@bp.route("/run", methods=["GET", "POST"])
@login_required
def run():
    if g.user.get("role") == "basic":
        flash("Basic users can view existing reports only.", "error")
        return redirect(url_for("analytics.reports"))
    user_id = int(g.user["id"])
    last_state = _get_run_state(user_id)
    execution_log = str(last_state.get("execution_log", ""))
    generated_report = last_state.get("generated_report")
    selected_portfolio_id = last_state.get("selected_portfolio_id")
    selected_valuation_date = last_state.get("selected_valuation_date", "")
    run_attempted = bool(last_state.get("run_attempted", False))
    run_status = str(last_state.get("run_status", ""))

    with get_db_cursor() as (_, cur):
        if g.user["role"] == "admin":
            cur.execute("SELECT id, portfolio_name FROM portfolios ORDER BY portfolio_name")
        else:
            cur.execute(
                """
                SELECT p.id, p.portfolio_name
                FROM portfolios p
                JOIN portfolios_users pu ON pu.portfolio_id = p.id
                WHERE pu.user_id = %s
                ORDER BY p.portfolio_name
                """,
                (int(g.user["id"]),),
            )
        portfolios = cur.fetchall()

        if selected_portfolio_id is None and portfolios:
            selected_portfolio_id = int(portfolios[0]["id"])
        if selected_portfolio_id is not None:
            cur.execute(
                "SELECT MAX(valuation_date) AS latest_date FROM portfolio_data_valuation_date WHERE portfolio_id = %s",
                (int(selected_portfolio_id),),
            )
            latest = cur.fetchone()
            if not selected_valuation_date and latest and latest["latest_date"]:
                selected_valuation_date = latest["latest_date"].isoformat()

    if request.method == "POST":
        if run_status == "running":
            flash("Analytics is already running for your session.", "error")
            return redirect(url_for("analytics.run"))
        try:
            portfolio_id = int(request.form.get("portfolio_id"))
        except Exception:
            return _render_run_failure(
                portfolios=portfolios,
                generated_report=generated_report,
                selected_portfolio_id=selected_portfolio_id,
                selected_valuation_date=selected_valuation_date,
                flash_message="Invalid portfolio selection.",
                log_message="Run failed before execution: invalid portfolio selection.",
            )
        selected_portfolio_id = portfolio_id
        valuation_date_raw = request.form.get("valuation_date")
        missing_price_action = request.form.get("missing_price_action", "abort")
        if missing_price_action not in {"abort", "prior_value"}:
            missing_price_action = "abort"
        selected_valuation_date = valuation_date_raw
        try:
            valuation_date = date.fromisoformat(valuation_date_raw)
        except Exception:
            return _render_run_failure(
                portfolios=portfolios,
                generated_report=generated_report,
                selected_portfolio_id=selected_portfolio_id,
                selected_valuation_date=selected_valuation_date,
                flash_message="Invalid valuation date.",
                log_message="Run failed before execution: invalid valuation date.",
            )

        if not user_can_access_portfolio(int(g.user["id"]), str(g.user["role"]), portfolio_id):
            return _render_run_failure(
                portfolios=portfolios,
                generated_report=generated_report,
                selected_portfolio_id=selected_portfolio_id,
                selected_valuation_date=selected_valuation_date,
                flash_message="No access to selected portfolio.",
                log_message="Run failed before execution: selected portfolio is not accessible for this user.",
            )

        with get_db_cursor() as (_, cur):
            cur.execute("SELECT portfolio_name FROM portfolios WHERE id = %s", (portfolio_id,))
            row = cur.fetchone()
            if not row:
                return _render_run_failure(
                    portfolios=portfolios,
                    generated_report=generated_report,
                    selected_portfolio_id=selected_portfolio_id,
                    selected_valuation_date=selected_valuation_date,
                    flash_message="Portfolio not found.",
                    log_message="Run failed before execution: portfolio not found in database.",
                )
            portfolio_name = row["portfolio_name"]

        _set_run_state(
            user_id,
            {
                "execution_log": "Analytics run is in progress...",
                "generated_report": None,
                "selected_portfolio_id": portfolio_id,
                "selected_valuation_date": valuation_date_raw,
                "run_attempted": True,
                "run_status": "running",
                "run_started_ts": time.time(),
                "run_finished_ts": None,
            },
        )
        worker = threading.Thread(
            target=_run_analytics_background,
            args=(user_id, portfolio_id, valuation_date, portfolio_name, missing_price_action),
            daemon=True,
        )
        worker.start()
        flash("Analytics started. This page will update when the run finishes.", "ok")
        return redirect(url_for("analytics.run"))

    return _render_run_page(
        portfolios=portfolios,
        execution_log=execution_log,
        generated_report=generated_report,
        selected_portfolio_id=selected_portfolio_id,
        selected_valuation_date=selected_valuation_date,
        run_attempted=run_attempted,
        run_status=run_status,
    )


@bp.route("/run/status")
@login_required
def run_status_api():
    if g.user.get("role") == "basic":
        return jsonify({"error": "Basic users can view existing reports only."}), 403
    user_id = int(g.user["id"])
    state = _get_run_state(user_id)
    return jsonify(
        {
            "execution_log": str(state.get("execution_log", "")),
            "generated_report": state.get("generated_report"),
            "selected_portfolio_id": state.get("selected_portfolio_id"),
            "selected_valuation_date": str(state.get("selected_valuation_date", "")),
            "run_attempted": bool(state.get("run_attempted", False)),
            "run_status": str(state.get("run_status", "")),
            "run_started_ts": state.get("run_started_ts"),
            "run_finished_ts": state.get("run_finished_ts"),
        }
    )


@bp.route("/performance-chart", methods=["GET", "POST"])
@login_required
def performance_chart():
    """Generate a standalone Plotly/Kaleido PDF chart for an allowed portfolio."""
    if g.user.get("role") == "basic":
        flash("Basic users can view existing reports only.", "error")
        return redirect(url_for("analytics.reports"))

    with get_db_cursor() as (_, cur):
        if g.user["role"] == "admin":
            cur.execute("SELECT id, portfolio_name FROM portfolios ORDER BY portfolio_name")
        else:
            cur.execute(
                """SELECT p.id, p.portfolio_name FROM portfolios p
                   JOIN portfolios_users pu ON pu.portfolio_id=p.id
                   WHERE pu.user_id=%s ORDER BY p.portfolio_name""",
                (int(g.user["id"]),),
            )
        portfolios = cur.fetchall()

    selected_portfolio_id = int(portfolios[0]["id"]) if portfolios else None
    selected_valuation_date = ""
    if request.method == "POST":
        try:
            selected_portfolio_id = int(request.form.get("portfolio_id", ""))
            valuation_date = date.fromisoformat(request.form.get("valuation_date", ""))
        except (TypeError, ValueError):
            flash("Select a valid portfolio and valuation date.", "error")
        else:
            if not user_can_access_portfolio(int(g.user["id"]), str(g.user["role"]), selected_portfolio_id):
                flash("No access to selected portfolio.", "error")
            else:
                portfolio = next((p for p in portfolios if int(p["id"]) == selected_portfolio_id), None)
                if portfolio is None:
                    flash("Portfolio not found.", "error")
                else:
                    reports_dir = Path(__file__).resolve().parent.parent / "risk_reports"
                    filename = (
                        f"performance_chart_{_sanitize_filename(str(portfolio['portfolio_name']))}_"
                        f"{valuation_date.isoformat()}.pdf"
                    )
                    try:
                        generate_performance_chart_pdf(selected_portfolio_id, valuation_date, reports_dir / filename)
                    except Exception as exc:
                        logging.getLogger(__name__).exception("Performance-chart generation failed")
                        flash(f"Could not generate the performance chart: {exc}", "error")
                    else:
                        flash("Performance-chart PDF generated.", "ok")
                        return redirect(url_for("analytics.report_download", name=filename))
        selected_valuation_date = request.form.get("valuation_date", "")

    if selected_portfolio_id is not None and not selected_valuation_date:
        with get_db_cursor() as (_, cur):
            cur.execute(
                "SELECT MAX(valuation_date) AS latest_date FROM portfolio_data_valuation_date WHERE portfolio_id=%s",
                (selected_portfolio_id,),
            )
            latest = cur.fetchone()
            if latest and latest["latest_date"]:
                selected_valuation_date = latest["latest_date"].isoformat()
    return render_template(
        "performance_chart.html",
        portfolios=portfolios,
        selected_portfolio_id=selected_portfolio_id,
        selected_valuation_date=selected_valuation_date,
    )


@bp.route("/normality-analysis", methods=["GET", "POST"])
@login_required
def normality_analysis():
    """Generate the ODS-style normality report for an allowed portfolio subject."""
    if g.user.get("role") == "basic":
        flash("Basic users can view existing reports only.", "error")
        return redirect(url_for("analytics.reports"))

    with get_db_cursor() as (_, cur):
        if g.user["role"] == "admin":
            cur.execute("SELECT id, portfolio_name FROM portfolios ORDER BY portfolio_name")
        else:
            cur.execute(
                """SELECT p.id, p.portfolio_name FROM portfolios p
                   JOIN portfolios_users pu ON pu.portfolio_id=p.id
                   WHERE pu.user_id=%s ORDER BY p.portfolio_name""",
                (int(g.user["id"]),),
            )
        portfolios = cur.fetchall()
        portfolio_ids = [int(row["id"]) for row in portfolios]
        security_map: dict[str, list[dict]] = {str(portfolio_id): [] for portfolio_id in portfolio_ids}
        if portfolio_ids:
            cur.execute(
                """SELECT DISTINCT ps.portfolio_id, s.code, s.security_name
                   FROM portfolio_securities ps JOIN securities s ON s.id=ps.security_id
                   WHERE ps.portfolio_id = ANY(%s)
                   ORDER BY ps.portfolio_id, s.code""",
                (portfolio_ids,),
            )
            for row in cur.fetchall():
                security_map[str(row["portfolio_id"])].append({"code": row["code"], "name": row["security_name"]})

    selected_portfolio_id = int(portfolios[0]["id"]) if portfolios else None
    selected_valuation_date = ""
    selected_subject = "portfolio"
    if request.method == "POST":
        selected_valuation_date = request.form.get("valuation_date", "")
        selected_subject = request.form.get("subject", "portfolio")
        try:
            selected_portfolio_id = int(request.form.get("portfolio_id", ""))
            valuation_date = date.fromisoformat(selected_valuation_date)
        except (TypeError, ValueError):
            flash("Select a valid portfolio and valuation date.", "error")
        else:
            if not user_can_access_portfolio(int(g.user["id"]), str(g.user["role"]), selected_portfolio_id):
                flash("No access to selected portfolio.", "error")
            else:
                portfolio = next((p for p in portfolios if int(p["id"]) == selected_portfolio_id), None)
                codes = {entry["code"] for entry in security_map.get(str(selected_portfolio_id), [])}
                subject_code = None if selected_subject == "portfolio" else selected_subject
                if portfolio is None or (subject_code is not None and subject_code not in codes):
                    flash("Select an available analysis subject for the portfolio.", "error")
                else:
                    reports_dir = Path(__file__).resolve().parent.parent / "risk_reports"
                    subject_name = "portfolio" if subject_code is None else _sanitize_filename(subject_code)
                    filename = (
                        f"normality_analysis_{_sanitize_filename(str(portfolio['portfolio_name']))}_"
                        f"{subject_name}_{valuation_date.isoformat()}.pdf"
                    )
                    try:
                        generate_normality_report_pdf(selected_portfolio_id, valuation_date, subject_code, reports_dir / filename)
                    except Exception as exc:
                        logging.getLogger(__name__).exception("Normality-report generation failed")
                        flash(f"Could not generate the normality report: {exc}", "error")
                    else:
                        flash("Normality-analysis PDF generated.", "ok")
                        return redirect(url_for("analytics.report_download", name=filename))

    if selected_portfolio_id is not None and not selected_valuation_date:
        with get_db_cursor() as (_, cur):
            cur.execute(
                "SELECT MAX(valuation_date) AS latest_date FROM portfolio_data_valuation_date WHERE portfolio_id=%s",
                (selected_portfolio_id,),
            )
            latest = cur.fetchone()
            if latest and latest["latest_date"]:
                selected_valuation_date = latest["latest_date"].isoformat()
    return render_template(
        "normality_analysis.html",
        portfolios=portfolios,
        security_map=security_map,
        selected_portfolio_id=selected_portfolio_id,
        selected_valuation_date=selected_valuation_date,
        selected_subject=selected_subject,
    )


@bp.route("/reports")
@login_required
def reports():
    reports_dir = Path(__file__).resolve().parent.parent / "risk_reports"
    reports_dir.mkdir(exist_ok=True)
    files = sorted(
        [
            *reports_dir.glob("risk_report_*.pdf"),
            *reports_dir.glob("detailed_analytics_*.xlsx"),
            *reports_dir.glob("performance_chart_*.pdf"),
            *reports_dir.glob("normality_analysis_*.pdf"),
        ],
        reverse=True,
    )

    visible = []
    if g.user["role"] == "admin":
        visible = files
    else:
        for f in files:
            if _can_access_report(f.name):
                visible.append(f)

    return render_template("analytics_reports.html", files=[f.name for f in visible])


@bp.route("/reports/<path:name>")
@login_required
def report_download(name: str):
    reports_dir = Path(__file__).resolve().parent.parent / "risk_reports"
    target = (reports_dir / name).resolve()
    if reports_dir.resolve() not in target.parents:
        flash("Report not found.", "error")
        return redirect(url_for("analytics.reports"))
    if not target.exists() or not target.is_file():
        flash("Report not found.", "error")
        return redirect(url_for("analytics.reports"))

    if not _can_access_report(target.name):
        flash("No access to this report.", "error")
        return redirect(url_for("analytics.reports"))

    return send_file(target, as_attachment=target.suffix.lower() in {".xlsx", ".docx"})


@bp.route("/reports/<path:name>/delete", methods=["POST"])
@admin_required
def report_delete(name: str):
    reports_dir = Path(__file__).resolve().parent.parent / "risk_reports"
    target = (reports_dir / name).resolve()
    if reports_dir.resolve() not in target.parents:
        flash("Report not found.", "error")
        return redirect(url_for("analytics.reports"))
    if not target.exists() or not target.is_file():
        flash("Report not found.", "error")
        return redirect(url_for("analytics.reports"))

    if not _can_access_report(target.name):
        flash("No access to this report.", "error")
        return redirect(url_for("analytics.reports"))

    target.unlink(missing_ok=True)
    flash(f"Report deleted: {target.name}", "ok")
    return redirect(url_for("analytics.reports"))
