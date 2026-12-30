"""Import dated manual portfolio prices and cash from a single wide CSV file."""

from __future__ import annotations

import csv
import io
import math
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class PortfolioCsvSchema:
    portfolio_id: int
    portfolio_name: str
    security_ids_by_code: dict[str, int]

    @property
    def price_codes(self) -> tuple[str, ...]:
        return tuple(self.security_ids_by_code)

    @property
    def columns(self) -> tuple[str, ...]:
        return ("date", "cash", *self.price_codes)

    @property
    def header(self) -> str:
        return ",".join(self.columns)


@dataclass(frozen=True)
class PortfolioCsvImportSummary:
    portfolio_name: str
    start_date: date
    end_date: date
    dates_imported: int
    prices_imported: int
    cash_balances_imported: int


def portfolio_csv_schema(cur, portfolio_id: int) -> PortfolioCsvSchema:
    """Return the exact CSV columns for a portfolio's manual price inputs."""
    cur.execute("SELECT id,portfolio_name FROM portfolios WHERE id=%s", (int(portfolio_id),))
    portfolio = cur.fetchone()
    if not portfolio:
        raise ValueError("Portfolio not found.")

    cur.execute(
        """SELECT s.id,s.code
           FROM portfolio_securities ps JOIN securities s ON s.id=ps.security_id
           WHERE ps.portfolio_id=%s AND lower(s.price_source)='manual'
             AND lower(COALESCE(s.asset_class,'')) <> 'cash'
           ORDER BY s.code""",
        (int(portfolio_id),),
    )
    security_rows = list(cur.fetchall())
    cur.execute(
        """SELECT s.id,s.code
           FROM portfolio_benchmarks pb JOIN securities s ON s.id=pb.security_id
           WHERE pb.portfolio_id=%s AND lower(s.price_source)='manual'
           ORDER BY pb.effective_from DESC LIMIT 1""",
        (int(portfolio_id),),
    )
    benchmark = cur.fetchone()
    if benchmark and all(int(row["id"]) != int(benchmark["id"]) for row in security_rows):
        security_rows.append(benchmark)

    return PortfolioCsvSchema(
        portfolio_id=int(portfolio["id"]),
        portfolio_name=str(portfolio["portfolio_name"]),
        security_ids_by_code={str(row["code"]): int(row["id"]) for row in security_rows},
    )


def _finite_number(value: str | None, label: str, row_number: int, *, positive: bool = False) -> float:
    try:
        result = float(str(value or "").strip())
    except ValueError as exc:
        raise ValueError(f"Row {row_number}: {label} must be a number.") from exc
    if not math.isfinite(result):
        raise ValueError(f"Row {row_number}: {label} must be finite.")
    if positive and result <= 0:
        raise ValueError(f"Row {row_number}: {label} must be greater than zero.")
    return result


def import_manual_portfolio_csv(
    cur, portfolio_id: int, csv_text: str
) -> PortfolioCsvImportSummary:
    """Upsert manual prices and direct portfolio cash from a wide CSV.

    The selected portfolio determines the required security-code columns.  Each
    row is a complete daily observation: ``date,cash,<manual security codes>``.
    """
    schema = portfolio_csv_schema(cur, portfolio_id)
    reader = csv.reader(io.StringIO(csv_text))
    try:
        supplied_columns = [column.strip() for column in next(reader)]
    except StopIteration as exc:
        raise ValueError("CSV is empty.") from exc

    if not supplied_columns or any(not column for column in supplied_columns):
        raise ValueError("CSV header contains an empty column name.")
    if len({column.casefold() for column in supplied_columns}) != len(supplied_columns):
        raise ValueError("CSV header contains duplicate column names.")
    if [column.casefold() for column in supplied_columns[:2]] != ["date", "cash"]:
        raise ValueError(f"CSV must begin with: {schema.header}")

    supplied_codes = supplied_columns[2:]
    expected_codes_by_fold = {code.casefold(): code for code in schema.price_codes}
    unknown_codes = [code for code in supplied_codes if code.casefold() not in expected_codes_by_fold]
    missing_codes = [
        code for code in schema.price_codes
        if code.casefold() not in {value.casefold() for value in supplied_codes}
    ]
    if unknown_codes or missing_codes or len(supplied_codes) != len(schema.price_codes):
        details = []
        if unknown_codes:
            details.append("unknown columns: " + ", ".join(unknown_codes))
        if missing_codes:
            details.append("missing columns: " + ", ".join(missing_codes))
        raise ValueError(f"CSV columns must be: {schema.header}. " + "; ".join(details))

    canonical_codes = [expected_codes_by_fold[code.casefold()] for code in supplied_codes]
    rows: list[tuple[date, float, dict[str, float]]] = []
    seen_dates: set[date] = set()
    for row_number, values in enumerate(reader, start=2):
        if not any(str(value).strip() for value in values):
            continue
        if len(values) != len(supplied_columns):
            raise ValueError(
                f"Row {row_number}: expected {len(supplied_columns)} columns, found {len(values)}."
            )
        try:
            observation_date = date.fromisoformat(values[0].strip())
        except ValueError as exc:
            raise ValueError(f"Row {row_number}: date must use YYYY-MM-DD.") from exc
        if observation_date in seen_dates:
            raise ValueError(f"Row {row_number}: duplicate date {observation_date.isoformat()}.")
        seen_dates.add(observation_date)
        cash = _finite_number(values[1], "cash", row_number)
        price_values = {
            code: _finite_number(value, code, row_number, positive=True)
            for code, value in zip(canonical_codes, values[2:], strict=True)
        }
        rows.append((observation_date, cash, price_values))

    if not rows:
        raise ValueError("CSV contains no data rows.")

    price_rows = []
    cash_rows = []
    for observation_date, cash, price_values in rows:
        cash_rows.append((int(portfolio_id), observation_date, cash))
        for code, price in price_values.items():
            price_rows.append((schema.security_ids_by_code[code], observation_date, price))

    cur.executemany(
        """INSERT INTO portfolio_data_valuation_date(portfolio_id,valuation_date)
           VALUES (%s,%s)
           ON CONFLICT (portfolio_id,valuation_date) DO NOTHING""",
        [(int(portfolio_id), observation_date) for observation_date, _, _ in rows],
    )
    if price_rows:
        cur.executemany(
            """INSERT INTO prices(security_id,date,closing_price)
               VALUES (%s,%s,%s)
               ON CONFLICT (security_id,date) DO UPDATE SET
                 closing_price=EXCLUDED.closing_price""",
            price_rows,
        )
    cur.executemany(
        """INSERT INTO portfolio_cash_balances(portfolio_id,date,amount)
           VALUES (%s,%s,%s)
           ON CONFLICT (portfolio_id,date) DO UPDATE SET amount=EXCLUDED.amount""",
        cash_rows,
    )
    dates = [row[0] for row in rows]
    return PortfolioCsvImportSummary(
        portfolio_name=schema.portfolio_name,
        start_date=min(dates),
        end_date=max(dates),
        dates_imported=len(rows),
        prices_imported=len(price_rows),
        cash_balances_imported=len(cash_rows),
    )
