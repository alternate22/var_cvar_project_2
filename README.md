# VaR/CVaR Portfolio Application

## Local setup

Install the packages in `requirements.txt`, then point the app to the local database with environment variables. The default database name is `var_cvar_2`; set `PGHOST`, `PGPORT`, `PGUSER`, and `PGPASSWORD` through your local environment or secret manager. Do not put database passwords in source files.

Schema changes and historical import utilities are retained under
`var_cvar/development_files/`. Some scripts there describe earlier schemas;
check their comments and prerequisites before running them against a database.

Run the local Flask app from `var_cvar_project_2` with `python run_web.py`. Reports are saved in `var_cvar/risk_reports/`.
Analytics reads the selected portfolio's prices directly from PostgreSQL into memory;
`transitory/prices.csv` is no longer part of normal processing.

## Profiles

- **Admin** manages users, portfolio assignments, security masters, dated terms, positions, and market data. Admins can delete reports.
- **Standard** can read assigned portfolios and launch analytics for them.
- **Basic** can read and download existing reports for assigned portfolios. Basic users cannot launch analytics or manage data.

## Effective dated settings

Portfolio calculation settings are stored in `portfolio_parameters` with an `effective_from` date, including confidence level, price-history controls, trading days per year, and the 6M/1Y/2Y observation windows. Manager/AMC fee terms are stored in `portfolio_security_parameters` with an effective date. Historical calculations select the latest settings that were valid on the selected valuation date.

## Manual portfolio prices and cash CSV

For individual corrections, administrators can use **Repair prices** to
find, add, edit or delete one security/date observation. Closing prices must
be positive. Prices belong to a security rather than a portfolio, so a
change affects every portfolio using that security. Reports already generated
are not automatically refreshed. A provider refresh may replace provider-sourced
prices.

Use **Portfolio price import** in the admin menu. Select one portfolio, then
upload one UTF-8 CSV containing a complete daily observation for every manual
security and the portfolio cash amount. The screen shows the exact header and
offers a template for each portfolio.

For the current Emerging_HF_Mgrs_AMC portfolio, the format is:

```csv
date,cash,Dubai,Kiruna,Miami,Zurich
2026-11-27,100000,701.22,249.85,742.11,553.04
2026-11-30,100000,705.18,250.31,745.66,556.10
```

`date` uses `YYYY-MM-DD`; `cash` is the direct amount in the portfolio currency
and may be negative; every security price must be positive. The importer writes
security valuations to `prices` and cash to `portfolio_cash_balances`. A manually
priced benchmark is included as an additional required column when one is assigned
to the portfolio. Provider-sourced securities are not included in this file.
Missing valuation-date records are created for imported dates; the importer never
changes portfolio positions.

Use **Price audit CSV** to download a read-only range extract of the securities,
effective cash balance, and benchmark prices used for audit. It is not necessarily
an import template because it can contain Yahoo-sourced benchmark values.

## Risk-free-rate CSV

The **Risk-free rate import** page accepts effective-dated annual rates:

```csv
kind,code,date,value
risk_free_rate,USD,2026-01-02,0.045
```

CSV uploads are limited to 16 MB.

For provider-sourced securities, set the price source to **Market data provider**.
The optional Yahoo symbol field maps an internal security code such as `SP500`
to the provider symbol such as `^GSPC`. Analytics refreshes provider histories
from each security's latest stored date through the requested valuation date.

## Target-capital allocation CSV

Target capital is used only to simulate the 6M, 1Y, and 2Y views with the same initial investment. It does not replace actual portfolio units. Upload it through **Target allocations** using:

```csv
portfolio_name,security_code,effective_from,target_capital
Emerging_HF_Mgrs_AMC,Zurich,2020-01-02,150000
Emerging_HF_Mgrs_AMC,LIQUIDITY,2020-01-02,100000
```

Use `LIQUIDITY` for the separate portfolio-level cash allocation. At each rolling-window start, the application derives virtual units as target capital divided by the fee-adjusted NAV at that date.

## Log-return attribution

The core portfolio return remains the natural logarithm of consecutive
aggregate fee-adjusted NAVs. Daily manager contributions use each signed
position's NAV change divided by the opening aggregate NAV, multiplied by
`log(1 + R) / R` (limit 1 at zero), where `R` is the aggregate relative NAV
change. Contributions therefore sum to the aggregate log return, and
covariance-based volatility contributions sum to portfolio volatility.
If cash balances vary, their NAV change is shown separately in Return
Contributions; this does not classify transfers as investment performance.

The marginal skewness/kurtosis analysis computes a daily counterfactual
log return with the selected holding's P&L removed and opening NAV
unchanged (as if replaced with cash for that day). It does not subtract
the weighted individual log return or renormalize the remaining holdings.

## Security position CSVs

The position importer links a holding to a portfolio. The recommended format uses
the portfolio name and security code directly:

```csv
portfolio_name,security_code,date,units,long_short
Emerging_HF_Mgrs_AMC,Zurich,2026-11-30,100,1
```

Cash is separate from security positions. Enter dated cash amounts through the
Cash Balances screen or alongside manual price observations through Portfolio
price import. The amount is stored and used directly in portfolio NAV, with no
price series or unit conversion.
The legacy ID-based header remains supported.

## Web deployment security settings

The local app generates a random session secret when `FLASK_SECRET_KEY` is unset. For production, the app refuses to start without `FLASK_SECRET_KEY` and `TRUSTED_HOSTS`. Production sessions use secure cookies by default. `ProxyFix` is off by default; enable it only behind a known reverse proxy and set the trusted forwarded-header hop counts to match that proxy.

Login failure state is stored in PostgreSQL so throttling works across workers and restarts. Report access is checked against assigned portfolios, and report deletion is admin only.
