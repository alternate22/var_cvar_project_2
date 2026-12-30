from datetime import timedelta
import logging

import pandas as pd
import yfinance as yf

from var_cvar.common import common_variables
from var_cvar.database import get_price_history, write_price_history

logger = logging.getLogger(__name__)


def _close_series(data: pd.DataFrame, code: str) -> pd.Series:
    if data.empty or "Close" not in data:
        return pd.Series(dtype=float)
    close = data["Close"]
    if isinstance(close, pd.DataFrame):
        if code in close.columns:
            close = close[code]
        elif len(close.columns) == 1:
            close = close.iloc[:, 0]
        else:
            raise RuntimeError(f"Yahoo returned ambiguous Close columns for {code}.")
    return pd.to_numeric(close, errors="coerce").dropna()


def main():
    common_data = common_variables(require_prices=False)
    requests = common_data.get("provider_price_requests", {})
    end_date = common_data["end_date"].date()
    initial_start = common_data["start_date"].date()

    if not requests:
        logger.info("No provider-priced holdings or benchmark are assigned; skipping Yahoo download.")
        return pd.DataFrame()

    fresh_frames = []
    for code, request in requests.items():
        start_date = request["start_date"] or initial_start
        provider_symbol = request["provider_symbol"]
        logger.info("Fetching %s (%s) from %s through %s", code, provider_symbol, start_date, end_date)
        try:
            raw = yf.download(
                provider_symbol,
                start=start_date,
                end=end_date + timedelta(days=1),
                auto_adjust=False,
                progress=False,
            )
        except Exception as exc:
            raise RuntimeError(f"Yahoo download failed for {code}: {exc}") from exc

        close = _close_series(raw, provider_symbol)
        if not close.empty:
            frame = close.to_frame(name=code)
            frame.index = pd.to_datetime(frame.index).tz_localize(None).normalize()
            fresh_frames.append(frame)
        else:
            # A no-trading-day response (weekend/holiday) is okay only if the
            # database already has a history for this security in the window.
            cached = get_price_history([code], initial_start, end_date)
            if cached.empty or code not in cached:
                raise RuntimeError(
                    f"Yahoo returned no prices for {code} and PostgreSQL has no cached history."
                )
            logger.warning("Yahoo returned no new rows for %s; using its stored price history.", code)

    if fresh_frames:
        fresh = pd.concat(fresh_frames, axis=1).sort_index()
        fresh.index.name = "Date"
        write_price_history(fresh)

    history = get_price_history(list(requests), initial_start, end_date)
    if history.empty:
        raise RuntimeError("No provider price history is available in PostgreSQL for this run.")
    missing = [code for code in requests if code not in history or history[code].dropna().empty]
    if missing:
        raise RuntimeError("No stored provider price history for: " + ", ".join(missing))
    history = history.reindex(columns=list(requests)).sort_index()
    logger.info(
        "Stored %s provider price observations for %s through %s in PostgreSQL.",
        int(history.notna().sum().sum()), ", ".join(requests), end_date,
    )
    return history


if __name__ == "__main__":
    main()
