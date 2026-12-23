# US Labour Market Monitor

A **zero-dependency Python + self-contained HTML** macroeconomic dashboard tracking the US labour market directly from live [FRED](https://fred.stlouisfed.org/) CSV endpoints, with automated weekly GitHub Actions refreshes.

## Features

- **Zero external dependencies**:
  - Data pipeline (`update_dashboard.py`) uses Python 3 standard library + `curl` (HTTP/2 with automatic HTTP/1.1 fallback, plus `urllib` fallback).
  - Dashboard (`index.html` and `us_labour_market_dashboard.html`) is completely self-contained with zero CDN requests, inline SVG charts, and embedded JSON data.
- **Interactive Analytics**:
  - Timeframe filters: `1Y`, `3Y`, `5Y`, `10Y`, `MAX`
  - **Trim 2020 COVID Scale** toggle to clip extreme Mar–Sep 2020 pandemic outliers when computing Y-axis scales
  - NBER recession shading (`USREC`), hover crosshairs with multi-series tooltips, Light/Dark theme toggle, and one-click CSV export
- **Derived Indicators**:
  - **Nonfarm Payrolls**: MoM change, Private vs. Government split (`PAYEMS − USPRIV`), and rolling 3M / 6M / 12M averages
  - **Initial Jobless Claims**: Weekly `ICSA` + computed 4-week moving average cross-checked against FRED's official `IC4WSA`
  - **Continued Claims**: Weekly `CCSA` + rolling 4-week moving average
  - **Unemployment & Sahm Rule**: `UNRATE` (U-3), `U6RATE` (U-6), U-6 minus U-3 spread, and the Sahm Rule Recession Indicator (`0.50 pp` trigger)
  - **Wage Growth**: Average Hourly Earnings (`CES0500000003`) level, MoM %, YoY %, and 3-month annualized %
  - **Labour Demand (JOLTS)**: Vacancy-to-Unemployed (`V/U`) ratio (`JTSJOL / UNEMPLOY`) and Quits Rate (`JTSQUR`)
  - **Labour Supply**: Prime-Age (25–54) Employment-Population Ratio (`LNS12300060`) and Overall LFPR (`CIVPART`)

## FRED Series Tracked (since 2004-01-01)

| Series ID | Description | Frequency |
|---|---|---|
| `PAYEMS` | Total Nonfarm Payrolls (Thousands) | Monthly |
| `USPRIV` | Total Private Payrolls (Thousands) | Monthly |
| `ICSA` | Initial Jobless Claims | Weekly |
| `IC4WSA` | 4-Week Moving Average of Initial Claims (cross-check) | Weekly |
| `CCSA` | Continued Claims (Insured Unemployment) | Weekly |
| `UNRATE` | Unemployment Rate (U-3) | Monthly |
| `U6RATE` | Broad Unemployment Rate (U-6) | Monthly |
| `UNEMPLOY` | Unemployment Level (Thousands) | Monthly |
| `CIVPART` | Labor Force Participation Rate | Monthly |
| `LNS12300060` | Prime-Age (25–54) Employment-Population Ratio | Monthly |
| `CES0500000003` | Average Hourly Earnings, Total Private | Monthly |
| `JTSJOL` | JOLTS Job Openings: Total Nonfarm | Monthly |
| `JTSQUR` | JOLTS Quits Rate: Total Nonfarm | Monthly |
| `USREC` | NBER Recession Indicator | Monthly |

## Quick Start

```bash
python3 update_dashboard.py
```

This fetches fresh CSVs from FRED and generates:
- `data/labour_data.json`
- `index.html`
- `us_labour_market_dashboard.html`

Open `index.html` directly in any browser — no web server or internet connection required after generation.

## Automation

### GitHub Actions (Included)
[`.github/workflows/weekly-update.yml`](.github/workflows/weekly-update.yml) runs automatically every **Monday at 08:00 AM HKT (`00:00 UTC`, cron `0 0 * * 1`)** and can also be triggered manually via `workflow_dispatch`. It refreshes FRED data, rebuilds the HTML dashboards, uploads build artifacts, commits/pushes changes back to `main`, and optionally emails a weekly KPI digest with `us_labour_market_dashboard.html` attached.

To fetch data reliably from GitHub Actions (avoiding `fredgraph.csv` HTTP 403 blocks on cloud runner IPs), get a free API key at https://fredaccount.stlouisfed.org/apikeys and add it as `FRED_API_KEY` under **Settings → Secrets and variables → Actions**. When `FRED_API_KEY` is unset, `update_dashboard.py` automatically falls back to `fredgraph.csv`.

### Weekly Email Delivery (SMTP via GitHub Actions)
`scripts/send_email.py` uses Python's standard library `smtplib` (zero external dependencies) to email an inline HTML KPI summary + live dashboard link + attached `us_labour_market_dashboard.html`.

To activate weekly emails (and API-backed FRED refreshes), add these repository secrets under **Settings → Secrets and variables → Actions**:

| Secret | Required | Default / Example |
|---|---|---|
| `FRED_API_KEY` | Recommended | Free key from [fredaccount.stlouisfed.org/apikeys](https://fredaccount.stlouisfed.org/apikeys) (falls back to `fredgraph.csv` if unset) |
| `SMTP_USER` | Yes (email) | Your sender email (e.g. `you@gmail.com`) |
| `SMTP_PASS` | Yes (email) | 16-character Gmail [App Password](https://myaccount.google.com/apppasswords) (or SMTP password) |
| `EMAIL_TO` | Yes (email) | Recipient email(s), comma-separated |
| `SMTP_HOST` | No | `smtp.gmail.com` |
| `SMTP_PORT` | No | `465` (SSL) or `587` (STARTTLS) |
| `EMAIL_FROM` | No | Defaults to `SMTP_USER` |

If the required SMTP secrets are not configured, the workflow skips the email step cleanly without failing.

### Local Automation Helpers
- `scripts/run_weekly_update.sh [--push]`: Runs `update_dashboard.py`, logs to `logs/weekly_update.log`, and optionally commits and pushes to `origin/main`.
- `scripts/install_automation.sh [--cron | --systemd | --launchd] [--push] [--uninstall] [--dry-run]`: Installs or removes a local Monday 08:00 HKT (`00:00 UTC`) schedule on Linux or macOS.
- `python3 scripts/send_email.py --dry-run`: Preview the email subject, size, and attachment locally without sending.
