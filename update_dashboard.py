#!/usr/bin/env python3
"""
US Labour Market Monitor — Zero-Dependency Data Pipeline & Dashboard Builder.

Fetches live FRED series from 2004-01-01 using the official FRED API
(api.stlouisfed.org) when FRED_API_KEY is configured, with automatic fallback to
fredgraph.csv via curl (HTTP/2 -> HTTP/1.1 fallback, plus urllib fallback).
Computes macroeconomic indicators, writes data/labour_data.json, and builds
self-contained zero-CDN HTML dashboards (index.html and us_labour_market_dashboard.html).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

START_DATE = "2004-01-01"
FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start_date}"
FRED_API_URL = (
    "https://api.stlouisfed.org/fred/series/observations"
    "?series_id={series_id}&api_key={api_key}&file_type=json&observation_start={start_date}"
)

SERIES_META: Dict[str, Dict[str, str]] = {
    "PAYEMS": {
        "name": "Total Nonfarm Payrolls",
        "units": "Thousands of Persons",
        "freq": "Monthly",
    },
    "USPRIV": {
        "name": "Total Private Payrolls",
        "units": "Thousands of Persons",
        "freq": "Monthly",
    },
    "ICSA": {
        "name": "Initial Jobless Claims",
        "units": "Number",
        "freq": "Weekly",
    },
    "IC4WSA": {
        "name": "Initial Claims 4-Week MA (FRED)",
        "units": "Number",
        "freq": "Weekly",
    },
    "CCSA": {
        "name": "Continued Claims (Insured Unemployment)",
        "units": "Number",
        "freq": "Weekly",
    },
    "UNRATE": {
        "name": "Unemployment Rate (U-3)",
        "units": "Percent",
        "freq": "Monthly",
    },
    "U6RATE": {
        "name": "Broad Unemployment Rate (U-6)",
        "units": "Percent",
        "freq": "Monthly",
    },
    "UNEMPLOY": {
        "name": "Unemployment Level",
        "units": "Thousands of Persons",
        "freq": "Monthly",
    },
    "CIVPART": {
        "name": "Labor Force Participation Rate",
        "units": "Percent",
        "freq": "Monthly",
    },
    "LNS12300060": {
        "name": "Prime-Age (25-54) Employment-Population Ratio",
        "units": "Percent",
        "freq": "Monthly",
    },
    "CES0500000003": {
        "name": "Average Hourly Earnings (Total Private)",
        "units": "Dollars per Hour",
        "freq": "Monthly",
    },
    "JTSJOL": {
        "name": "JOLTS Job Openings: Total Nonfarm",
        "units": "Thousands",
        "freq": "Monthly",
    },
    "JTSQUR": {
        "name": "JOLTS Quits Rate: Total Nonfarm",
        "units": "Percent",
        "freq": "Monthly",
    },
    "USREC": {
        "name": "NBER Recession Indicator",
        "units": "Binary (0/1)",
        "freq": "Monthly",
    },
}


def fetch_csv_text(series_id: str, start_date: str = START_DATE, timeout: int = 30) -> Tuple[str, str]:
    """Fetch a FRED CSV using curl (HTTP/2 -> HTTP/1.1 fallback), then urllib."""
    url = FRED_CSV_URL.format(series_id=series_id, start_date=start_date)
    curl_bin = shutil.which("curl")
    errors: List[str] = []

    if curl_bin:
        attempts = [
            ("--http2", "curl/http2", 1),
            ("--http1.1", "curl/http1.1", 1),
            ("--http1.1", "curl/http1.1", 2),
        ]
        for proto_flag, label, attempt in attempts:
            cmd = [
                curl_bin,
                "-fsSL",
                proto_flag,
                "--connect-timeout",
                "10",
                "--max-time",
                str(timeout),
                url,
            ]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
            except subprocess.TimeoutExpired:
                errors.append(f"{label} attempt {attempt}: subprocess timeout")
                continue
            if proc.returncode == 0 and proc.stdout and "," in proc.stdout.splitlines()[0]:
                return proc.stdout, label
            err = (proc.stderr or f"exit {proc.returncode}").strip()
            errors.append(f"{label} attempt {attempt}: {err}")
            if proto_flag == "--http1.1":
                time.sleep(0.5 * attempt)

    # Pure-stdlib fallback if curl is unavailable or failed
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            if body and "," in body.splitlines()[0]:
                return body, "urllib"
    except Exception as exc:
        errors.append(f"urllib: {exc}")

    raise RuntimeError(f"Failed to fetch {series_id} from {url}: " + " | ".join(errors))


def parse_fred_csv(csv_text: str) -> List[Tuple[str, float]]:
    """Parse FRED CSV text into sorted (YYYY-MM-DD, float) tuples, skipping missing '.' values."""
    rows: List[Tuple[str, float]] = []
    reader = csv.reader(io.StringIO(csv_text))
    header = next(reader, None)
    if not header or len(header) < 2:
        return rows
    for row in reader:
        if len(row) < 2:
            continue
        date_str = row[0].strip()
        val_str = row[1].strip()
        if not date_str or not val_str or val_str == ".":
            continue
        try:
            val = float(val_str)
            if math.isfinite(val):
                rows.append((date_str, val))
        except ValueError:
            continue
    rows.sort(key=lambda x: x[0])
    return rows


def _redact(text: str, secret: str) -> str:
    """Redact a secret string (such as an API key) from log/error text."""
    return text.replace(secret, "***") if secret else text


def fetch_fred_api(
    series_id: str,
    api_key: str,
    start_date: str = START_DATE,
    timeout: int = 30,
) -> Tuple[str, str]:
    """Fetch FRED observations JSON via official API using curl (HTTP/2 -> HTTP/1.1), then urllib."""
    url = FRED_API_URL.format(series_id=series_id, api_key=api_key, start_date=start_date)
    safe_url = _redact(url, api_key)
    curl_bin = shutil.which("curl")
    errors: List[str] = []

    if curl_bin:
        attempts = [
            ("--http2", "fred_api/http2", 1),
            ("--http1.1", "fred_api/http1.1", 1),
            ("--http1.1", "fred_api/http1.1", 2),
        ]
        for proto_flag, label, attempt in attempts:
            cmd = [
                curl_bin,
                "-fsSL",
                proto_flag,
                "--connect-timeout",
                "10",
                "--max-time",
                str(timeout),
                url,
            ]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
            except subprocess.TimeoutExpired:
                errors.append(f"{label} attempt {attempt}: subprocess timeout")
                continue
            if proc.returncode == 0 and proc.stdout and '"observations"' in proc.stdout:
                return proc.stdout, label
            err = _redact((proc.stderr or f"exit {proc.returncode}").strip(), api_key)
            errors.append(f"{label} attempt {attempt}: {err}")
            if proto_flag == "--http1.1":
                time.sleep(0.5 * attempt)

    # Pure-stdlib fallback if curl is unavailable or failed
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            if body and '"observations"' in body:
                return body, "fred_api/urllib"
            errors.append("fred_api/urllib: unexpected response body")
    except Exception as exc:
        errors.append(f"fred_api/urllib: {_redact(str(exc), api_key)}")

    raise RuntimeError(f"Failed to fetch {series_id} from {safe_url}: " + " | ".join(errors))


def parse_fred_json(json_text: str) -> List[Tuple[str, float]]:
    """Parse FRED API JSON observations into sorted (YYYY-MM-DD, float) tuples."""
    payload = json.loads(json_text)
    if not isinstance(payload, dict) or "observations" not in payload:
        raise ValueError("Invalid FRED API JSON payload: missing 'observations'")
    observations = payload["observations"]
    if not isinstance(observations, list):
        raise ValueError("Invalid FRED API JSON payload: 'observations' is not a list")

    rows: List[Tuple[str, float]] = []
    for obs in observations:
        if not isinstance(obs, dict):
            continue
        date_str = str(obs.get("date", "")).strip()
        val_str = str(obs.get("value", "")).strip()
        if not date_str or not val_str or val_str == ".":
            continue
        try:
            val = float(val_str)
            if math.isfinite(val):
                rows.append((date_str, val))
        except ValueError:
            continue
    rows.sort(key=lambda x: x[0])
    return rows


def fetch_series(
    series_id: str,
    start_date: str = START_DATE,
    timeout: int = 30,
    api_key: str = "",
) -> Tuple[List[Tuple[str, float]], str]:
    """Fetch and parse a FRED series via official API (if key set), falling back to fredgraph.csv."""
    if api_key:
        try:
            json_text, transport = fetch_fred_api(
                series_id, api_key=api_key, start_date=start_date, timeout=timeout
            )
            rows = parse_fred_json(json_text)
            if rows:
                return rows, transport
            raise ValueError("FRED API returned zero valid observations.")
        except Exception as exc:
            safe_err = _redact(str(exc), api_key)
            print(f"  [WARN] {series_id}: FRED API failed ({safe_err}); falling back to fredgraph.csv")

    csv_text, transport = fetch_csv_text(series_id, start_date=start_date, timeout=timeout)
    rows = parse_fred_csv(csv_text)
    if not rows:
        raise RuntimeError(f"FRED series {series_id} returned zero valid observations.")
    return rows, transport


def rolling_mean(values: List[Optional[float]], window: int) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    for i in range(len(values)):
        if i + 1 < window:
            out.append(None)
            continue
        slice_vals = values[i + 1 - window : i + 1]
        if any(v is None for v in slice_vals):
            out.append(None)
        else:
            out.append(sum(v for v in slice_vals if v is not None) / window)
    return out


def rnum(val: Optional[float], digits: int = 2) -> Optional[float]:
    if val is None or not math.isfinite(val):
        return None
    return round(val, digits)


def extract_recession_spans(usrec: List[Tuple[str, float]]) -> List[Dict[str, str]]:
    """Convert binary monthly USREC series into NBER recession [start, end] spans."""
    spans: List[Dict[str, str]] = []
    in_rec = False
    start = ""
    prev_date = ""
    for date_str, val in usrec:
        is_rec = val >= 0.5
        if is_rec and not in_rec:
            start = date_str
            in_rec = True
        elif not is_rec and in_rec:
            spans.append({"start": start, "end": date_str})
            in_rec = False
        prev_date = date_str
    if in_rec and start:
        spans.append({"start": start, "end": prev_date})
    return spans


def build_dataset(raw: Dict[str, List[Tuple[str, float]]], transports: Dict[str, str]) -> Dict:
    """Compute all derived labour market indicators and package into a clean dict."""
    maps: Dict[str, Dict[str, float]] = {k: dict(v) for k, v in raw.items()}

    # 1. Nonfarm Payrolls (MoM & 3M/6M/12M rolling averages + Private/Gov split)
    payems_dates = [d for d, _ in raw["PAYEMS"]]
    payrolls_rows: List[Dict] = []
    nfp_mom_list: List[Optional[float]] = []
    priv_mom_list: List[Optional[float]] = []
    gov_mom_list: List[Optional[float]] = []

    for i, d in enumerate(payems_dates):
        total = maps["PAYEMS"].get(d)
        priv = maps["USPRIV"].get(d)
        if i == 0:
            nfp_mom = priv_mom = gov_mom = None
        else:
            prev_d = payems_dates[i - 1]
            prev_total = maps["PAYEMS"].get(prev_d)
            prev_priv = maps["USPRIV"].get(prev_d)
            nfp_mom = (total - prev_total) if (total is not None and prev_total is not None) else None
            priv_mom = (priv - prev_priv) if (priv is not None and prev_priv is not None) else None
            gov_mom = (nfp_mom - priv_mom) if (nfp_mom is not None and priv_mom is not None) else None
        nfp_mom_list.append(nfp_mom)
        priv_mom_list.append(priv_mom)
        gov_mom_list.append(gov_mom)

    nfp_ma3 = rolling_mean(nfp_mom_list, 3)
    nfp_ma6 = rolling_mean(nfp_mom_list, 6)
    nfp_ma12 = rolling_mean(nfp_mom_list, 12)
    priv_ma3 = rolling_mean(priv_mom_list, 3)
    gov_ma3 = rolling_mean(gov_mom_list, 3)

    for i, d in enumerate(payems_dates):
        if i == 0:
            continue
        payrolls_rows.append(
            {
                "date": d,
                "level": rnum(maps["PAYEMS"].get(d), 1),
                "total_mom": rnum(nfp_mom_list[i], 1),
                "private_mom": rnum(priv_mom_list[i], 1),
                "gov_mom": rnum(gov_mom_list[i], 1),
                "ma3": rnum(nfp_ma3[i], 1),
                "ma6": rnum(nfp_ma6[i], 1),
                "ma12": rnum(nfp_ma12[i], 1),
                "private_ma3": rnum(priv_ma3[i], 1),
                "gov_ma3": rnum(gov_ma3[i], 1),
            }
        )

    # 2. Initial Jobless Claims (Weekly + 4W MA + IC4WSA cross-check)
    icsa_dates = [d for d, _ in raw["ICSA"]]
    icsa_vals: List[Optional[float]] = [maps["ICSA"].get(d) for d in icsa_dates]
    icsa_ma4 = rolling_mean(icsa_vals, 4)

    initial_claims_rows: List[Dict] = []
    diffs: List[float] = []
    latest_cc: Dict[str, Optional[object]] = {
        "date": None,
        "calc_ma4": None,
        "fred_ic4wsa": None,
        "diff": None,
    }
    for i, d in enumerate(icsa_dates):
        ic4 = maps["IC4WSA"].get(d)
        calc = icsa_ma4[i]
        diff = (calc - ic4) if (calc is not None and ic4 is not None) else None
        if diff is not None:
            diffs.append(abs(diff))
            latest_cc = {
                "date": d,
                "calc_ma4": rnum(calc, 1),
                "fred_ic4wsa": rnum(ic4, 1),
                "diff": rnum(diff, 1),
            }
        initial_claims_rows.append(
            {
                "date": d,
                "icsa": rnum(icsa_vals[i], 0),
                "ma4_calc": rnum(calc, 1),
                "ic4wsa": rnum(ic4, 1),
            }
        )

    ic4wsa_cross_check = {
        "matched_weeks": len(diffs),
        "max_abs_diff": rnum(max(diffs), 1) if diffs else None,
        "mean_abs_diff": rnum(sum(diffs) / len(diffs), 2) if diffs else None,
        "latest": latest_cc,
    }

    # 3. Continued Claims (Weekly + 4W MA)
    ccsa_dates = [d for d, _ in raw["CCSA"]]
    ccsa_vals: List[Optional[float]] = [maps["CCSA"].get(d) for d in ccsa_dates]
    ccsa_ma4 = rolling_mean(ccsa_vals, 4)
    continued_claims_rows = [
        {
            "date": d,
            "ccsa": rnum(ccsa_vals[i], 0),
            "ma4": rnum(ccsa_ma4[i], 1),
        }
        for i, d in enumerate(ccsa_dates)
    ]

    # 4. Unemployment, Sahm Rule & Participation
    unrate_dates = sorted(
        set(maps["UNRATE"].keys())
        | set(maps["U6RATE"].keys())
        | set(maps["CIVPART"].keys())
        | set(maps["LNS12300060"].keys())
    )
    unrate_vals: List[Optional[float]] = [maps["UNRATE"].get(d) for d in unrate_dates]
    unrate_ma3 = rolling_mean(unrate_vals, 3)

    unemployment_rows: List[Dict] = []
    for i, d in enumerate(unrate_dates):
        u3 = maps["UNRATE"].get(d)
        u6 = maps["U6RATE"].get(d)
        spread = (u6 - u3) if (u3 is not None and u6 is not None) else None
        sahm: Optional[float] = None
        if unrate_ma3[i] is not None and i >= 14:
            window = [v for v in unrate_ma3[max(0, i - 12) : i + 1] if v is not None]
            if len(window) >= 12:
                sahm = max(0.0, unrate_ma3[i] - min(window))
        unemployment_rows.append(
            {
                "date": d,
                "unrate": rnum(u3, 2),
                "u6rate": rnum(u6, 2),
                "spread": rnum(spread, 2),
                "unrate_ma3": rnum(unrate_ma3[i], 2),
                "sahm": rnum(sahm, 2),
                "civpart": rnum(maps["CIVPART"].get(d), 2),
                "epop_25_54": rnum(maps["LNS12300060"].get(d), 2),
            }
        )

    # 5. Average Hourly Earnings (Level, MoM%, YoY%, 3M Annualized%)
    ahe_dates = [d for d, _ in raw["CES0500000003"]]
    ahe_vals = [maps["CES0500000003"][d] for d in ahe_dates]
    wages_rows: List[Dict] = []
    for i, d in enumerate(ahe_dates):
        cur = ahe_vals[i]
        mom = ((cur / ahe_vals[i - 1]) - 1.0) * 100.0 if i >= 1 else None
        ann_3m = (((cur / ahe_vals[i - 3]) ** 4) - 1.0) * 100.0 if i >= 3 else None
        yoy = ((cur / ahe_vals[i - 12]) - 1.0) * 100.0 if i >= 12 else None
        wages_rows.append(
            {
                "date": d,
                "ahe": rnum(cur, 2),
                "mom_pct": rnum(mom, 2),
                "ann_3m_pct": rnum(ann_3m, 2),
                "yoy_pct": rnum(yoy, 2),
            }
        )

    # 6. JOLTS V/U Ratio & Quits Rate
    jolts_dates = sorted(set(maps["JTSJOL"].keys()) | set(maps["JTSQUR"].keys()))
    jolts_rows: List[Dict] = []
    for d in jolts_dates:
        openings = maps["JTSJOL"].get(d)
        unemp = maps["UNEMPLOY"].get(d)
        quits = maps["JTSQUR"].get(d)
        vu = (openings / unemp) if (openings is not None and unemp is not None and unemp > 0) else None
        jolts_rows.append(
            {
                "date": d,
                "openings": rnum(openings, 1),
                "unemployed": rnum(unemp, 1),
                "vu_ratio": rnum(vu, 2),
                "quits_rate": rnum(quits, 2),
            }
        )

    recessions = extract_recession_spans(raw["USREC"])

    # Helper to grab latest non-null observation from a list of dicts
    def latest_pair(rows: List[Dict], key: str) -> Tuple[Optional[Dict], Optional[Dict]]:
        valid = [r for r in rows if r.get(key) is not None]
        if not valid:
            return None, None
        return valid[-1], (valid[-2] if len(valid) >= 2 else None)

    nfp_cur, nfp_prev = latest_pair(payrolls_rows, "total_mom")
    ic_cur, ic_prev = latest_pair(initial_claims_rows, "icsa")
    cc_cur, cc_prev = latest_pair(continued_claims_rows, "ccsa")
    u3_cur, u3_prev = latest_pair(unemployment_rows, "unrate")
    sahm_cur, sahm_prev = latest_pair(unemployment_rows, "sahm")
    wage_cur, wage_prev = latest_pair(wages_rows, "yoy_pct")
    jolts_cur, jolts_prev = latest_pair(jolts_rows, "vu_ratio")
    epop_cur, epop_prev = latest_pair(unemployment_rows, "epop_25_54")

    summary = {
        "nfp": {
            "date": nfp_cur["date"] if nfp_cur else None,
            "total_mom": nfp_cur["total_mom"] if nfp_cur else None,
            "prev_total_mom": nfp_prev["total_mom"] if nfp_prev else None,
            "ma3": nfp_cur["ma3"] if nfp_cur else None,
            "ma6": nfp_cur["ma6"] if nfp_cur else None,
            "ma12": nfp_cur["ma12"] if nfp_cur else None,
            "private_mom": nfp_cur["private_mom"] if nfp_cur else None,
            "gov_mom": nfp_cur["gov_mom"] if nfp_cur else None,
        },
        "initial_claims": {
            "date": ic_cur["date"] if ic_cur else None,
            "icsa": ic_cur["icsa"] if ic_cur else None,
            "prev_icsa": ic_prev["icsa"] if ic_prev else None,
            "ma4_calc": ic_cur["ma4_calc"] if ic_cur else None,
            "ic4wsa": ic_cur["ic4wsa"] if ic_cur else None,
        },
        "continued_claims": {
            "date": cc_cur["date"] if cc_cur else None,
            "ccsa": cc_cur["ccsa"] if cc_cur else None,
            "prev_ccsa": cc_prev["ccsa"] if cc_prev else None,
            "ma4": cc_cur["ma4"] if cc_cur else None,
        },
        "unemployment": {
            "date": u3_cur["date"] if u3_cur else None,
            "unrate": u3_cur["unrate"] if u3_cur else None,
            "prev_unrate": u3_prev["unrate"] if u3_prev else None,
            "u6rate": u3_cur["u6rate"] if u3_cur else None,
            "spread": u3_cur["spread"] if u3_cur else None,
        },
        "sahm": {
            "date": sahm_cur["date"] if sahm_cur else None,
            "value": sahm_cur["sahm"] if sahm_cur else None,
            "prev_value": sahm_prev["sahm"] if sahm_prev else None,
            "threshold": 0.50,
            "triggered": bool(sahm_cur and sahm_cur["sahm"] is not None and sahm_cur["sahm"] >= 0.50),
        },
        "wages": {
            "date": wage_cur["date"] if wage_cur else None,
            "ahe": wage_cur["ahe"] if wage_cur else None,
            "yoy_pct": wage_cur["yoy_pct"] if wage_cur else None,
            "prev_yoy_pct": wage_prev["yoy_pct"] if wage_prev else None,
            "ann_3m_pct": wage_cur["ann_3m_pct"] if wage_cur else None,
            "mom_pct": wage_cur["mom_pct"] if wage_cur else None,
        },
        "jolts": {
            "date": jolts_cur["date"] if jolts_cur else None,
            "vu_ratio": jolts_cur["vu_ratio"] if jolts_cur else None,
            "prev_vu_ratio": jolts_prev["vu_ratio"] if jolts_prev else None,
            "openings": jolts_cur["openings"] if jolts_cur else None,
            "quits_rate": jolts_cur["quits_rate"] if jolts_cur else None,
        },
        "participation": {
            "date": epop_cur["date"] if epop_cur else None,
            "epop_25_54": epop_cur["epop_25_54"] if epop_cur else None,
            "prev_epop_25_54": epop_prev["epop_25_54"] if epop_prev else None,
            "civpart": epop_cur["civpart"] if epop_cur else None,
        },
    }

    now_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "meta": {
            "title": "US Labour Market Monitor",
            "generated_at_utc": now_utc,
            "start_date": START_DATE,
            "source": "Federal Reserve Economic Data (FRED), Federal Reserve Bank of St. Louis",
            "series": {
                sid: {
                    **meta,
                    "count": len(raw[sid]),
                    "first_date": raw[sid][0][0] if raw[sid] else None,
                    "last_date": raw[sid][-1][0] if raw[sid] else None,
                    "transport": transports.get(sid, "unknown"),
                }
                for sid, meta in SERIES_META.items()
            },
            "ic4wsa_cross_check": ic4wsa_cross_check,
        },
        "summary": summary,
        "recessions": recessions,
        "series": {
            "payrolls": payrolls_rows,
            "initial_claims": initial_claims_rows,
            "continued_claims": continued_claims_rows,
            "unemployment": unemployment_rows,
            "wages": wages_rows,
            "jolts": jolts_rows,
        },
    }


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>US Labour Market Monitor — FRED Live Dashboard</title>
<style>
  :root {
    --bg: #0b1019;
    --bg-elev: #121a28;
    --bg-card: #151f30;
    --bg-hover: #1b2840;
    --border: #25344d;
    --text: #e8eef7;
    --text-muted: #93a4bd;
    --text-dim: #6b7d97;
    --grid: rgba(147, 164, 189, 0.14);
    --axis: rgba(147, 164, 189, 0.35);
    --recession: rgba(239, 68, 68, 0.13);
    --recession-stroke: rgba(239, 68, 68, 0.25);
    --accent: #38bdf8;
    --blue: #3b82f6;
    --cyan: #22d3ee;
    --emerald: #10b981;
    --amber: #f59e0b;
    --rose: #f43f5e;
    --violet: #a78bfa;
    --slate: #94a3b8;
    --shadow: 0 8px 24px rgba(0, 0, 0, 0.28);
    --tooltip-bg: rgba(11, 16, 25, 0.96);
  }
  [data-theme="light"] {
    --bg: #f4f6fa;
    --bg-elev: #ffffff;
    --bg-card: #ffffff;
    --bg-hover: #eef2f8;
    --border: #dce3ee;
    --text: #0f172a;
    --text-muted: #475569;
    --text-dim: #64748b;
    --grid: rgba(15, 23, 42, 0.08);
    --axis: rgba(15, 23, 42, 0.25);
    --recession: rgba(225, 29, 72, 0.10);
    --recession-stroke: rgba(225, 29, 72, 0.22);
    --accent: #0284c7;
    --blue: #2563eb;
    --cyan: #0891b2;
    --emerald: #059669;
    --amber: #d97706;
    --rose: #e11d48;
    --violet: #7c3aed;
    --slate: #64748b;
    --shadow: 0 4px 16px rgba(15, 23, 42, 0.07);
    --tooltip-bg: rgba(255, 255, 255, 0.98);
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Helvetica, Arial, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
    font-variant-numeric: tabular-nums;
    min-height: 100vh;
  }
  .container {
    max-width: 1460px;
    margin: 0 auto;
    padding: 20px 22px 48px;
  }
  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    padding-bottom: 18px;
    margin-bottom: 18px;
    border-bottom: 1px solid var(--border);
  }
  .brand h1 {
    font-size: 1.45rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .badge-live {
    font-size: 0.7rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    padding: 3px 8px;
    border-radius: 999px;
    background: rgba(16, 185, 129, 0.14);
    color: var(--emerald);
    border: 1px solid rgba(16, 185, 129, 0.35);
  }
  .subtitle {
    margin-top: 4px;
    font-size: 0.84rem;
    color: var(--text-muted);
  }
  .controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
  .btn-group {
    display: inline-flex;
    background: var(--bg-elev);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 2px;
  }
  .btn-group button {
    background: transparent;
    border: none;
    color: var(--text-muted);
    font-size: 0.8rem;
    font-weight: 600;
    padding: 6px 11px;
    border-radius: 6px;
    cursor: pointer;
    transition: background 0.15s, color 0.15s;
  }
  .btn-group button:hover {
    color: var(--text);
    background: var(--bg-hover);
  }
  .btn-group button.active {
    background: var(--accent);
    color: #fff;
  }
  .ctrl-btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: var(--bg-elev);
    border: 1px solid var(--border);
    color: var(--text);
    font-size: 0.8rem;
    font-weight: 600;
    padding: 7px 12px;
    border-radius: 8px;
    cursor: pointer;
    transition: background 0.15s, border-color 0.15s;
  }
  .ctrl-btn:hover { background: var(--bg-hover); }
  .ctrl-btn.active {
    border-color: var(--amber);
    background: rgba(245, 158, 11, 0.14);
    color: var(--amber);
  }
  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 12px;
    margin-bottom: 20px;
  }
  @media (max-width: 1120px) { .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  @media (max-width: 600px) { .kpi-grid { grid-template-columns: 1fr; } }
  .kpi-card {
    background: var(--bg-card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 14px 16px;
    box-shadow: var(--shadow);
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .kpi-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .kpi-label {
    font-size: 0.74rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-muted);
  }
  .kpi-date {
    font-size: 0.72rem;
    color: var(--text-dim);
  }
  .kpi-value {
    font-size: 1.55rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    margin-top: 2px;
  }
  .kpi-sub {
    font-size: 0.79rem;
    color: var(--text-muted);
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
  .pill {
    font-size: 0.71rem;
    font-weight: 600;
    padding: 1px 7px;
    border-radius: 999px;
  }
  .pill-ok { background: rgba(16, 185, 129, 0.15); color: var(--emerald); }
  .pill-warn { background: rgba(245, 158, 11, 0.16); color: var(--amber); }
  .pill-alert { background: rgba(244, 63, 94, 0.16); color: var(--rose); }
  .pill-neutral { background: rgba(148, 163, 184, 0.16); color: var(--text-muted); }

  .charts-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16px;
  }
  @media (max-width: 980px) { .charts-grid { grid-template-columns: 1fr; } }
  .chart-card {
    background: var(--bg-card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px 16px 12px;
    box-shadow: var(--shadow);
    display: flex;
    flex-direction: column;
  }
  .chart-card.wide { grid-column: span 2; }
  @media (max-width: 980px) { .chart-card.wide { grid-column: span 1; } }
  .chart-head {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 6px;
  }
  .chart-title {
    font-size: 0.98rem;
    font-weight: 700;
    letter-spacing: -0.01em;
  }
  .chart-meta {
    font-size: 0.75rem;
    color: var(--text-dim);
  }
  .legend {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    font-size: 0.75rem;
    color: var(--text-muted);
    margin-bottom: 8px;
  }
  .legend-item {
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .swatch {
    width: 11px;
    height: 3px;
    border-radius: 2px;
    display: inline-block;
  }
  .swatch.box { height: 9px; width: 9px; border-radius: 2px; }
  .swatch.dashed {
    background: transparent !important;
    border-top: 2px dashed;
    height: 0;
  }
  .chart-wrap {
    position: relative;
    width: 100%;
    height: 280px;
  }
  .chart-card.wide .chart-wrap { height: 320px; }
  .chart-wrap svg {
    width: 100%;
    height: 100%;
    display: block;
    overflow: visible;
  }
  .tooltip {
    position: fixed;
    pointer-events: none;
    z-index: 999;
    background: var(--tooltip-bg);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 9px 12px;
    font-size: 0.78rem;
    box-shadow: 0 10px 28px rgba(0, 0, 0, 0.35);
    min-width: 195px;
    display: none;
  }
  .tooltip-date {
    font-weight: 700;
    margin-bottom: 5px;
    padding-bottom: 4px;
    border-bottom: 1px solid var(--border);
    color: var(--text);
  }
  .tooltip-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 14px;
    padding: 1.5px 0;
  }
  .tooltip-label {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    color: var(--text-muted);
  }
  .tooltip-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    display: inline-block;
  }
  .tooltip-val { font-weight: 600; color: var(--text); }

  footer {
    margin-top: 26px;
    padding-top: 16px;
    border-top: 1px solid var(--border);
    font-size: 0.78rem;
    color: var(--text-muted);
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .verify-bar {
    background: var(--bg-card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px 14px;
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 10px;
    align-items: center;
  }
  .series-tags {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .series-tag {
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 0.71rem;
    background: var(--bg-elev);
    border: 1px solid var(--border);
    padding: 2px 7px;
    border-radius: 5px;
    color: var(--text-muted);
  }
</style>
</head>
<body>
<div class="container">
  <header>
    <div class="brand">
      <h1>US Labour Market Monitor <span class="badge-live">FRED Live</span></h1>
      <div class="subtitle" id="metaSubtitle">Loading FRED labour market series...</div>
    </div>
    <div class="controls">
      <div class="btn-group" id="rangeGroup" role="group" aria-label="Timeframe">
        <button data-range="1Y">1Y</button>
        <button data-range="3Y">3Y</button>
        <button data-range="5Y" class="active">5Y</button>
        <button data-range="10Y">10Y</button>
        <button data-range="MAX">MAX</button>
      </div>
      <button class="ctrl-btn active" id="covidToggle" title="Clip extreme 2020 COVID-19 outliers when scaling Y-axes">
        Trim 2020 COVID Scale: ON
      </button>
      <button class="ctrl-btn" id="themeToggle" title="Toggle Light / Dark theme">
        Light Mode
      </button>
      <button class="ctrl-btn" id="csvExport" title="Download visible dataset as CSV">
        Export CSV
      </button>
    </div>
  </header>

  <section class="kpi-grid" id="kpiGrid"></section>

  <section class="charts-grid">
    <article class="chart-card wide">
      <div class="chart-head">
        <div class="chart-title">Nonfarm Payrolls — Monthly Change &amp; Rolling Averages</div>
        <div class="chart-meta">Thousands of jobs (PAYEMS, USPRIV, Gov = Total − Private)</div>
      </div>
      <div class="legend">
        <span class="legend-item"><span class="swatch box" style="background:var(--blue)"></span>Private MoM</span>
        <span class="legend-item"><span class="swatch box" style="background:var(--violet)"></span>Gov MoM</span>
        <span class="legend-item"><span class="swatch" style="background:var(--emerald)"></span>3M Avg</span>
        <span class="legend-item"><span class="swatch" style="background:var(--amber)"></span>6M Avg</span>
        <span class="legend-item"><span class="swatch dashed" style="border-color:var(--cyan)"></span>12M Avg</span>
        <span class="legend-item"><span class="swatch box" style="background:var(--recession);border:1px solid var(--recession-stroke)"></span>NBER Recession</span>
      </div>
      <div class="chart-wrap" id="chart-payrolls"></div>
    </article>

    <article class="chart-card">
      <div class="chart-head">
        <div class="chart-title">Initial Jobless Claims &amp; 4-Week MA</div>
        <div class="chart-meta">Weekly SA, thousands (ICSA vs. IC4WSA)</div>
      </div>
      <div class="legend">
        <span class="legend-item"><span class="swatch" style="background:var(--slate)"></span>Weekly ICSA</span>
        <span class="legend-item"><span class="swatch" style="background:var(--accent)"></span>4W MA (Calc)</span>
        <span class="legend-item"><span class="swatch dashed" style="border-color:var(--amber)"></span>FRED IC4WSA</span>
      </div>
      <div class="chart-wrap" id="chart-icsa"></div>
    </article>

    <article class="chart-card">
      <div class="chart-head">
        <div class="chart-title">Continued Claims &amp; 4-Week MA</div>
        <div class="chart-meta">Insured Unemployment, thousands (CCSA)</div>
      </div>
      <div class="legend">
        <span class="legend-item"><span class="swatch" style="background:var(--slate)"></span>Weekly CCSA</span>
        <span class="legend-item"><span class="swatch" style="background:var(--violet)"></span>4W MA</span>
      </div>
      <div class="chart-wrap" id="chart-ccsa"></div>
    </article>

    <article class="chart-card">
      <div class="chart-head">
        <div class="chart-title">Unemployment Rate — U-3 &amp; U-6</div>
        <div class="chart-meta">Percent, SA (UNRATE, U6RATE)</div>
      </div>
      <div class="legend">
        <span class="legend-item"><span class="swatch" style="background:var(--blue)"></span>U-3 Headline</span>
        <span class="legend-item"><span class="swatch" style="background:var(--rose)"></span>U-6 Broad</span>
      </div>
      <div class="chart-wrap" id="chart-unrate"></div>
    </article>

    <article class="chart-card">
      <div class="chart-head">
        <div class="chart-title">Sahm Rule Recession Indicator</div>
        <div class="chart-meta">3M U-3 Avg minus 12M prior low (0.50 pp trigger)</div>
      </div>
      <div class="legend">
        <span class="legend-item"><span class="swatch" style="background:var(--rose)"></span>Sahm Indicator (pp)</span>
        <span class="legend-item"><span class="swatch dashed" style="border-color:var(--amber)"></span>0.50 pp Threshold</span>
      </div>
      <div class="chart-wrap" id="chart-sahm"></div>
    </article>

    <article class="chart-card">
      <div class="chart-head">
        <div class="chart-title">Wage Growth — Average Hourly Earnings</div>
        <div class="chart-meta">Total Private, YoY % vs. 3M Annualized % (CES0500000003)</div>
      </div>
      <div class="legend">
        <span class="legend-item"><span class="swatch" style="background:var(--emerald)"></span>YoY %</span>
        <span class="legend-item"><span class="swatch" style="background:var(--cyan)"></span>3M Annualized %</span>
      </div>
      <div class="chart-wrap" id="chart-wages"></div>
    </article>

    <article class="chart-card">
      <div class="chart-head">
        <div class="chart-title">Labour Demand — JOLTS V/U Ratio &amp; Quits Rate</div>
        <div class="chart-meta">Left: Openings / Unemployed · Right: Quits Rate % (JTSJOL, UNEMPLOY, JTSQUR)</div>
      </div>
      <div class="legend">
        <span class="legend-item"><span class="swatch" style="background:var(--amber)"></span>V/U Ratio (L)</span>
        <span class="legend-item"><span class="swatch" style="background:var(--cyan)"></span>Quits Rate % (R)</span>
        <span class="legend-item"><span class="swatch dashed" style="border-color:var(--slate)"></span>V/U = 1.0</span>
      </div>
      <div class="chart-wrap" id="chart-jolts"></div>
    </article>

    <article class="chart-card wide">
      <div class="chart-head">
        <div class="chart-title">Labour Supply — Prime-Age EPOP (25–54) &amp; Participation Rate</div>
        <div class="chart-meta">Left: Prime-Age 25–54 EPOP % (LNS12300060) · Right: Overall LFPR % (CIVPART)</div>
      </div>
      <div class="legend">
        <span class="legend-item"><span class="swatch" style="background:var(--emerald)"></span>Prime-Age 25–54 EPOP % (L)</span>
        <span class="legend-item"><span class="swatch" style="background:var(--blue)"></span>Overall LFPR % (R)</span>
      </div>
      <div class="chart-wrap" id="chart-supply"></div>
    </article>
  </section>

  <footer>
    <div class="verify-bar" id="verifyBar"></div>
    <div class="series-tags" id="seriesTags"></div>
  </footer>
</div>

<div class="tooltip" id="tooltip"></div>

<script>
const DATA = __LABOUR_DATA_JSON__;

const state = {
  range: "5Y",
  trimCovid: true,
  theme: localStorage.getItem("us-labour-theme") || "dark",
};

const COVID_START = "2020-03-01";
const COVID_END = "2020-09-30";

function applyTheme() {
  document.documentElement.setAttribute("data-theme", state.theme);
  document.getElementById("themeToggle").textContent =
    state.theme === "dark" ? "Light Mode" : "Dark Mode";
  localStorage.setItem("us-labour-theme", state.theme);
}

function fmtSigned(v, dec = 0, suffix = "") {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const sign = v > 0 ? "+" : "";
  return `${sign}${Number(v).toLocaleString("en-US", {
    minimumFractionDigits: dec,
    maximumFractionDigits: dec,
  })}${suffix}`;
}

function fmtNum(v, dec = 0, suffix = "") {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return `${Number(v).toLocaleString("en-US", {
    minimumFractionDigits: dec,
    maximumFractionDigits: dec,
  })}${suffix}`;
}

function fmtDateShort(iso) {
  if (!iso) return "—";
  const [y, m, d] = iso.split("-");
  const months = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  return d === "01" ? `${months[Number(m)-1]} ${y}` : `${months[Number(m)-1]} ${Number(d)}, ${y}`;
}

function parseDateMs(iso) {
  return Date.parse(iso + "T00:00:00Z");
}

function getCutoffMs(rows) {
  if (!rows.length || state.range === "MAX") return -Infinity;
  const maxDate = rows[rows.length - 1].date;
  const dt = new Date(maxDate + "T00:00:00Z");
  const years = { "1Y": 1, "3Y": 3, "5Y": 5, "10Y": 10 }[state.range] || 5;
  dt.setUTCFullYear(dt.getUTCFullYear() - years);
  return dt.getTime();
}

function filterRows(rows) {
  const cutoff = getCutoffMs(rows);
  return rows.filter(r => parseDateMs(r.date) >= cutoff);
}

function isCovidDate(iso) {
  return iso >= COVID_START && iso <= COVID_END;
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function renderHeaderAndKpis() {
  const m = DATA.meta;
  const s = DATA.summary;
  document.getElementById("metaSubtitle").textContent =
    `Updated ${m.generated_at_utc.replace("T", " ").replace("Z", " UTC")} · Latest NFP: ${fmtDateShort(s.nfp.date)} · Latest Claims: ${fmtDateShort(s.initial_claims.date)} · Source: FRED`;

  const sahmStatus = s.sahm.triggered
    ? `<span class="pill pill-alert">Triggered (&ge;0.50)</span>`
    : (s.sahm.value !== null && s.sahm.value >= 0.35)
      ? `<span class="pill pill-warn">Watch</span>`
      : `<span class="pill pill-ok">Below 0.50</span>`;

  const nfpDelta = (s.nfp.total_mom !== null && s.nfp.prev_total_mom !== null)
    ? s.nfp.total_mom - s.nfp.prev_total_mom : null;
  const icDelta = (s.initial_claims.icsa !== null && s.initial_claims.prev_icsa !== null)
    ? s.initial_claims.icsa - s.initial_claims.prev_icsa : null;
  const ccDelta = (s.continued_claims.ccsa !== null && s.continued_claims.prev_ccsa !== null)
    ? s.continued_claims.ccsa - s.continued_claims.prev_ccsa : null;
  const u3Delta = (s.unemployment.unrate !== null && s.unemployment.prev_unrate !== null)
    ? s.unemployment.unrate - s.unemployment.prev_unrate : null;

  const cards = [
    {
      label: "Nonfarm Payrolls (MoM)",
      date: fmtDateShort(s.nfp.date),
      value: `${fmtSigned(s.nfp.total_mom, 0)}k`,
      sub: `<span>3M Avg: <b>${fmtSigned(s.nfp.ma3, 0)}k</b></span><span>Priv ${fmtSigned(s.nfp.private_mom, 0)}k · Gov ${fmtSigned(s.nfp.gov_mom, 0)}k</span>`,
      pill: nfpDelta !== null ? `<span class="pill pill-neutral">${fmtSigned(nfpDelta, 0)}k vs prior</span>` : "",
    },
    {
      label: "Initial Jobless Claims",
      date: fmtDateShort(s.initial_claims.date),
      value: `${fmtNum(s.initial_claims.icsa / 1000, 1)}k`,
      sub: `<span>4W MA: <b>${fmtNum(s.initial_claims.ma4_calc / 1000, 1)}k</b></span>`,
      pill: icDelta !== null ? `<span class="pill ${icDelta <= 0 ? 'pill-ok' : 'pill-warn'}">${fmtSigned(icDelta / 1000, 1)}k WoW</span>` : "",
    },
    {
      label: "Continued Claims",
      date: fmtDateShort(s.continued_claims.date),
      value: `${fmtNum(s.continued_claims.ccsa / 1000000, 2)}M`,
      sub: `<span>4W MA: <b>${fmtNum(s.continued_claims.ma4 / 1000000, 2)}M</b></span>`,
      pill: ccDelta !== null ? `<span class="pill ${ccDelta <= 0 ? 'pill-ok' : 'pill-warn'}">${fmtSigned(ccDelta / 1000, 0)}k WoW</span>` : "",
    },
    {
      label: "Unemployment Rate (U-3)",
      date: fmtDateShort(s.unemployment.date),
      value: `${fmtNum(s.unemployment.unrate, 1)}%`,
      sub: `<span>U-6: <b>${fmtNum(s.unemployment.u6rate, 1)}%</b></span><span>Spread: ${fmtNum(s.unemployment.spread, 1)} pp</span>`,
      pill: u3Delta !== null ? `<span class="pill ${u3Delta <= 0 ? 'pill-ok' : 'pill-warn'}">${fmtSigned(u3Delta, 1)} pp</span>` : "",
    },
    {
      label: "Sahm Rule Indicator",
      date: fmtDateShort(s.sahm.date),
      value: `${fmtNum(s.sahm.value, 2)} pp`,
      sub: `<span>Prior: <b>${fmtNum(s.sahm.prev_value, 2)} pp</b></span>`,
      pill: sahmStatus,
    },
    {
      label: "Avg Hourly Earnings",
      date: fmtDateShort(s.wages.date),
      value: `${fmtNum(s.wages.yoy_pct, 2)}% YoY`,
      sub: `<span>3M Ann: <b>${fmtNum(s.wages.ann_3m_pct, 2)}%</b></span><span>$${fmtNum(s.wages.ahe, 2)}/hr</span>`,
      pill: `<span class="pill pill-neutral">${fmtSigned(s.wages.mom_pct, 2)}% MoM</span>`,
    },
    {
      label: "JOLTS V/U Ratio",
      date: fmtDateShort(s.jolts.date),
      value: `${fmtNum(s.jolts.vu_ratio, 2)}x`,
      sub: `<span>Openings: <b>${fmtNum(s.jolts.openings / 1000, 2)}M</b></span><span>Quits: <b>${fmtNum(s.jolts.quits_rate, 1)}%</b></span>`,
      pill: "",
    },
    {
      label: "Prime-Age EPOP (25–54)",
      date: fmtDateShort(s.participation.date),
      value: `${fmtNum(s.participation.epop_25_54, 1)}%`,
      sub: `<span>Overall LFPR: <b>${fmtNum(s.participation.civpart, 1)}%</b></span>`,
      pill: "",
    },
  ];

  document.getElementById("kpiGrid").innerHTML = cards.map(c => `
    <div class="kpi-card">
      <div class="kpi-top">
        <span class="kpi-label">${c.label}</span>
        <span class="kpi-date">${c.date}</span>
      </div>
      <div class="kpi-value">${c.value}</div>
      <div class="kpi-sub">${c.sub} ${c.pill}</div>
    </div>
  `).join("");

  const cc = m.ic4wsa_cross_check;
  document.getElementById("verifyBar").innerHTML = `
    <div>
      <b>IC4WSA Cross-Check:</b> Computed 4-week MA of <code>ICSA</code> verified against FRED <code>IC4WSA</code> across
      <b>${fmtNum(cc.matched_weeks)}</b> weeks (max abs diff: <b>${fmtNum(cc.max_abs_diff, 1)}</b>,
      latest ${cc.latest.date}: calc ${fmtNum(cc.latest.calc_ma4, 1)} vs FRED ${fmtNum(cc.latest.fred_ic4wsa, 1)}).
    </div>
    <div><span class="pill pill-ok">Zero-CDN · Self-Contained SVG</span></div>
  `;

  document.getElementById("seriesTags").innerHTML = Object.entries(m.series).map(([id, info]) =>
    `<span class="series-tag" title="${info.name} (${info.first_date} to ${info.last_date}, ${info.count} obs)">${id}: ${info.last_date || "—"}</span>`
  ).join("");
}

function niceTicks(minVal, maxVal, count = 5) {
  if (!Number.isFinite(minVal) || !Number.isFinite(maxVal)) return [0, 1];
  if (minVal === maxVal) { minVal -= 1; maxVal += 1; }
  const span = maxVal - minVal;
  const rawStep = span / Math.max(1, count - 1);
  const mag = Math.pow(10, Math.floor(Math.log10(rawStep)));
  const norm = rawStep / mag;
  const step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10) * mag;
  const lo = Math.floor(minVal / step) * step;
  const hi = Math.ceil(maxVal / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step * 0.25; v += step) {
    ticks.push(Math.abs(v) < 1e-10 ? 0 : Number(v.toFixed(6)));
  }
  return ticks;
}

function computeDomain(rows, keys, opts = {}) {
  const vals = [];
  for (const r of rows) {
    if (state.trimCovid && opts.trimCovid !== false && isCovidDate(r.date)) continue;
    for (const k of keys) {
      const v = r[k];
      if (v !== null && v !== undefined && Number.isFinite(v)) vals.push(v);
    }
  }
  if (!vals.length) {
    for (const r of rows) {
      for (const k of keys) {
        const v = r[k];
        if (v !== null && v !== undefined && Number.isFinite(v)) vals.push(v);
      }
    }
  }
  let lo = Math.min(...vals);
  let hi = Math.max(...vals);
  if (opts.includeZero) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
  if (opts.minFloor !== undefined) lo = Math.min(lo, opts.minFloor);
  if (opts.maxCeil !== undefined) hi = Math.max(hi, opts.maxCeil);
  const pad = (hi - lo) * 0.08 || 1;
  if (!opts.exactFloor) lo -= pad;
  hi += pad;
  if (opts.nonNegative) lo = Math.max(0, lo);
  const ticks = niceTicks(lo, hi, opts.tickCount || 5);
  return { min: ticks[0], max: ticks[ticks.length - 1], ticks };
}

const tooltipEl = document.getElementById("tooltip");

function showTooltip(evt, dateStr, items) {
  tooltipEl.innerHTML = `
    <div class="tooltip-date">${fmtDateShort(dateStr)}</div>
    ${items.map(it => `
      <div class="tooltip-row">
        <span class="tooltip-label"><span class="tooltip-dot" style="background:${it.color}"></span>${it.label}</span>
        <span class="tooltip-val">${it.text}</span>
      </div>
    `).join("")}
  `;
  tooltipEl.style.display = "block";
  const pad = 14;
  const tw = tooltipEl.offsetWidth;
  const th = tooltipEl.offsetHeight;
  let left = evt.clientX + pad;
  let top = evt.clientY - th / 2;
  if (left + tw > window.innerWidth - 10) left = evt.clientX - tw - pad;
  if (top < 10) top = 10;
  if (top + th > window.innerHeight - 10) top = window.innerHeight - th - 10;
  tooltipEl.style.left = `${left}px`;
  tooltipEl.style.top = `${top}px`;
}

function hideTooltip() {
  tooltipEl.style.display = "none";
}

function drawChart(containerId, config) {
  const el = document.getElementById(containerId);
  if (!el) return;
  const rows = filterRows(config.rows);
  if (rows.length < 2) {
    el.innerHTML = `<div style="padding:24px;color:var(--text-dim)">No data in range</div>`;
    return;
  }

  const width = Math.max(320, el.clientWidth || 600);
  const height = el.clientHeight || 280;
  const hasRight = Boolean(config.rightAxis);
  const pad = { top: 14, right: hasRight ? 54 : 18, bottom: 28, left: 54 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const times = rows.map(r => parseDateMs(r.date));
  const tMin = times[0];
  const tMax = times[times.length - 1];
  const xScale = t => pad.left + ((t - tMin) / Math.max(1, tMax - tMin)) * plotW;

  const leftDomain = computeDomain(rows, config.leftKeys, config.leftOpts || {});
  const yLeft = v => {
    const clamped = Math.max(leftDomain.min, Math.min(leftDomain.max, v));
    return pad.top + (1 - (clamped - leftDomain.min) / Math.max(1e-9, leftDomain.max - leftDomain.min)) * plotH;
  };

  let rightDomain = null;
  let yRight = null;
  if (hasRight) {
    rightDomain = computeDomain(rows, config.rightAxis.keys, config.rightAxis.opts || {});
    yRight = v => {
      const clamped = Math.max(rightDomain.min, Math.min(rightDomain.max, v));
      return pad.top + (1 - (clamped - rightDomain.min) / Math.max(1e-9, rightDomain.max - rightDomain.min)) * plotH;
    };
  }

  const clipId = `clip-${containerId}`;
  const gridColor = cssVar("--grid");
  const axisColor = cssVar("--axis");
  const textDim = cssVar("--text-dim");
  const recFill = cssVar("--recession");

  const parts = [];
  parts.push(`<svg viewBox="0 0 ${width} ${height}" xmlns="http://www.w3.org/2000/svg">`);
  parts.push(`<defs><clipPath id="${clipId}"><rect x="${pad.left}" y="${pad.top}" width="${plotW}" height="${plotH}"/></clipPath></defs>`);

  // Recession shading
  parts.push(`<g clip-path="url(#${clipId})">`);
  for (const rec of DATA.recessions) {
    const rs = parseDateMs(rec.start);
    const re = parseDateMs(rec.end);
    if (re < tMin || rs > tMax) continue;
    const x1 = Math.max(pad.left, xScale(rs));
    const x2 = Math.min(pad.left + plotW, xScale(re));
    if (x2 > x1) {
      parts.push(`<rect x="${x1.toFixed(1)}" y="${pad.top}" width="${(x2 - x1).toFixed(1)}" height="${plotH}" fill="${recFill}"/>`);
    }
  }
  parts.push(`</g>`);

  // Horizontal gridlines & left Y ticks
  for (const tv of leftDomain.ticks) {
    const y = yLeft(tv);
    parts.push(`<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${pad.left + plotW}" y2="${y.toFixed(1)}" stroke="${gridColor}" stroke-width="1"/>`);
    const label = config.leftTickFmt ? config.leftTickFmt(tv) : fmtNum(tv, 1);
    parts.push(`<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="11" fill="${textDim}">${label}</text>`);
  }

  // Right Y ticks
  if (hasRight) {
    for (const tv of rightDomain.ticks) {
      const y = yRight(tv);
      const label = config.rightAxis.tickFmt ? config.rightAxis.tickFmt(tv) : fmtNum(tv, 1);
      parts.push(`<text x="${pad.left + plotW + 8}" y="${(y + 4).toFixed(1)}" text-anchor="start" font-size="11" fill="${textDim}">${label}</text>`);
    }
  }

  // X-axis ticks (5-7 clean date labels)
  const tickCount = Math.min(7, Math.max(4, Math.floor(plotW / 110)));
  for (let i = 0; i < tickCount; i++) {
    const idx = Math.round((i / Math.max(1, tickCount - 1)) * (rows.length - 1));
    const x = xScale(times[idx]);
    const iso = rows[idx].date;
    const lbl = state.range === "1Y" ? fmtDateShort(iso) : iso.slice(0, 7);
    parts.push(`<line x1="${x.toFixed(1)}" y1="${pad.top + plotH}" x2="${x.toFixed(1)}" y2="${pad.top + plotH + 4}" stroke="${axisColor}" stroke-width="1"/>`);
    parts.push(`<text x="${x.toFixed(1)}" y="${height - 7}" text-anchor="middle" font-size="11" fill="${textDim}">${lbl}</text>`);
  }

  // Reference lines (zero or threshold)
  parts.push(`<g clip-path="url(#${clipId})">`);
  for (const ref of (config.refLines || [])) {
    const yFn = ref.axis === "right" && yRight ? yRight : yLeft;
    const y = yFn(ref.value);
    parts.push(`<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${pad.left + plotW}" y2="${y.toFixed(1)}" stroke="${ref.color}" stroke-width="${ref.width || 1.2}" ${ref.dash ? `stroke-dasharray="${ref.dash}"` : ""}/>`);
  }

  // Stacked/split bars (used for Private + Gov payrolls)
  if (config.bars) {
    const bw = Math.max(1.8, Math.min(12, (plotW / rows.length) * 0.68));
    const y0 = yLeft(0);
    for (let i = 0; i < rows.length; i++) {
      const r = rows[i];
      const x = xScale(times[i]) - bw / 2;
      let posBase = 0;
      let negBase = 0;
      for (const b of config.bars) {
        const v = r[b.key];
        if (v === null || v === undefined) continue;
        if (v >= 0) {
          const yTop = yLeft(posBase + v);
          const yBot = yLeft(posBase);
          const h = Math.max(0.5, yBot - yTop);
          parts.push(`<rect x="${x.toFixed(1)}" y="${yTop.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" fill="${b.color}" opacity="${b.opacity || 0.72}"/>`);
          posBase += v;
        } else {
          const yTop = yLeft(negBase);
          const yBot = yLeft(negBase + v);
          const h = Math.max(0.5, yBot - yTop);
          parts.push(`<rect x="${x.toFixed(1)}" y="${yTop.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" fill="${b.color}" opacity="${b.opacity || 0.72}"/>`);
          negBase += v;
        }
      }
    }
  }

  // Area + Lines
  for (const line of config.lines) {
    const yFn = line.axis === "right" && yRight ? yRight : yLeft;
    let dPath = "";
    let segStarted = false;
    let areaPts = [];
    for (let i = 0; i < rows.length; i++) {
      const v = rows[i][line.key];
      if (v === null || v === undefined || !Number.isFinite(v)) {
        segStarted = false;
        continue;
      }
      const x = xScale(times[i]);
      const y = yFn(v);
      dPath += `${segStarted ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`;
      segStarted = true;
      if (line.area) areaPts.push([x, y]);
    }
    if (line.area && areaPts.length > 1) {
      const baseY = yFn(0);
      const aPath = `M${areaPts[0][0].toFixed(1)},${baseY.toFixed(1)} ` +
        areaPts.map(p => `L${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ") +
        ` L${areaPts[areaPts.length - 1][0].toFixed(1)},${baseY.toFixed(1)} Z`;
      parts.push(`<path d="${aPath}" fill="${line.color}" opacity="0.14"/>`);
    }
    if (dPath) {
      parts.push(`<path d="${dPath}" fill="none" stroke="${line.color}" stroke-width="${line.width || 2}" ${line.dash ? `stroke-dasharray="${line.dash}"` : ""} stroke-linejoin="round" stroke-linecap="round"/>`);
    }
  }

  // Crosshair elements
  parts.push(`<line class="xhair" x1="0" y1="${pad.top}" x2="0" y2="${pad.top + plotH}" stroke="${axisColor}" stroke-width="1" stroke-dasharray="3,3" style="display:none"/>`);
  parts.push(`</g>`);

  // Interaction overlay
  parts.push(`<rect class="overlay" x="${pad.left}" y="${pad.top}" width="${plotW}" height="${plotH}" fill="transparent" style="cursor:crosshair"/>`);
  parts.push(`</svg>`);

  el.innerHTML = parts.join("");

  const svg = el.querySelector("svg");
  const overlay = svg.querySelector(".overlay");
  const xhair = svg.querySelector(".xhair");

  overlay.addEventListener("mousemove", evt => {
    const rect = svg.getBoundingClientRect();
    const mx = ((evt.clientX - rect.left) / rect.width) * width;
    const ratio = Math.max(0, Math.min(1, (mx - pad.left) / plotW));
    const targetTime = tMin + ratio * (tMax - tMin);
    let lo = 0, hi = times.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (times[mid] < targetTime) lo = mid + 1;
      else hi = mid;
    }
    let idx = lo;
    if (idx > 0 && Math.abs(times[idx - 1] - targetTime) < Math.abs(times[idx] - targetTime)) {
      idx = idx - 1;
    }
    const r = rows[idx];
    const cx = xScale(times[idx]);
    xhair.setAttribute("x1", cx.toFixed(1));
    xhair.setAttribute("x2", cx.toFixed(1));
    xhair.style.display = "block";
    showTooltip(evt, r.date, config.tooltip(r));
  });

  overlay.addEventListener("mouseleave", () => {
    xhair.style.display = "none";
    hideTooltip();
  });
}

function renderAllCharts() {
  const cBlue = cssVar("--blue");
  const cCyan = cssVar("--cyan");
  const cEmerald = cssVar("--emerald");
  const cAmber = cssVar("--amber");
  const cRose = cssVar("--rose");
  const cViolet = cssVar("--violet");
  const cSlate = cssVar("--slate");
  const cAccent = cssVar("--accent");
  const cAxis = cssVar("--axis");

  drawChart("chart-payrolls", {
    rows: DATA.series.payrolls,
    leftKeys: ["total_mom", "private_mom", "gov_mom", "ma3", "ma6", "ma12"],
    leftOpts: { includeZero: true },
    leftTickFmt: v => `${fmtNum(v, 0)}k`,
    refLines: [{ value: 0, color: cAxis, width: 1.2 }],
    bars: [
      { key: "private_mom", color: cBlue, opacity: 0.65 },
      { key: "gov_mom", color: cViolet, opacity: 0.72 },
    ],
    lines: [
      { key: "ma3", color: cEmerald, width: 2.3 },
      { key: "ma6", color: cAmber, width: 1.9 },
      { key: "ma12", color: cCyan, width: 1.7, dash: "5,3" },
    ],
    tooltip: r => [
      { label: "Total MoM", color: cAccent, text: `${fmtSigned(r.total_mom, 0)}k` },
      { label: "Private MoM", color: cBlue, text: `${fmtSigned(r.private_mom, 0)}k` },
      { label: "Gov MoM", color: cViolet, text: `${fmtSigned(r.gov_mom, 0)}k` },
      { label: "3M Avg", color: cEmerald, text: `${fmtSigned(r.ma3, 0)}k` },
      { label: "6M Avg", color: cAmber, text: `${fmtSigned(r.ma6, 0)}k` },
      { label: "12M Avg", color: cCyan, text: `${fmtSigned(r.ma12, 0)}k` },
    ],
  });

  drawChart("chart-icsa", {
    rows: DATA.series.initial_claims,
    leftKeys: ["icsa", "ma4_calc", "ic4wsa"],
    leftOpts: { nonNegative: true },
    leftTickFmt: v => `${fmtNum(v / 1000, 0)}k`,
    lines: [
      { key: "icsa", color: cSlate, width: 1.2 },
      { key: "ma4_calc", color: cAccent, width: 2.3 },
      { key: "ic4wsa", color: cAmber, width: 1.6, dash: "4,3" },
    ],
    tooltip: r => [
      { label: "Weekly ICSA", color: cSlate, text: `${fmtNum(r.icsa / 1000, 1)}k` },
      { label: "4W MA (Calc)", color: cAccent, text: `${fmtNum(r.ma4_calc / 1000, 1)}k` },
      { label: "FRED IC4WSA", color: cAmber, text: `${fmtNum(r.ic4wsa / 1000, 1)}k` },
    ],
  });

  drawChart("chart-ccsa", {
    rows: DATA.series.continued_claims,
    leftKeys: ["ccsa", "ma4"],
    leftOpts: { nonNegative: true },
    leftTickFmt: v => `${fmtNum(v / 1000000, 2)}M`,
    lines: [
      { key: "ccsa", color: cSlate, width: 1.2 },
      { key: "ma4", color: cViolet, width: 2.3 },
    ],
    tooltip: r => [
      { label: "Weekly CCSA", color: cSlate, text: `${fmtNum(r.ccsa / 1000000, 2)}M` },
      { label: "4W MA", color: cViolet, text: `${fmtNum(r.ma4 / 1000000, 2)}M` },
    ],
  });

  drawChart("chart-unrate", {
    rows: DATA.series.unemployment,
    leftKeys: ["unrate", "u6rate"],
    leftOpts: { nonNegative: true },
    leftTickFmt: v => `${fmtNum(v, 1)}%`,
    lines: [
      { key: "unrate", color: cBlue, width: 2.2 },
      { key: "u6rate", color: cRose, width: 2.0 },
    ],
    tooltip: r => [
      { label: "U-3 Rate", color: cBlue, text: `${fmtNum(r.unrate, 1)}%` },
      { label: "U-6 Rate", color: cRose, text: `${fmtNum(r.u6rate, 1)}%` },
      { label: "U-6 − U-3", color: cSlate, text: `${fmtNum(r.spread, 1)} pp` },
    ],
  });

  drawChart("chart-sahm", {
    rows: DATA.series.unemployment.filter(r => r.sahm !== null),
    leftKeys: ["sahm"],
    leftOpts: { nonNegative: true, exactFloor: true, maxCeil: 0.65 },
    leftTickFmt: v => `${fmtNum(v, 2)}`,
    refLines: [{ value: 0.50, color: cAmber, width: 1.6, dash: "5,4" }],
    lines: [
      { key: "sahm", color: cRose, width: 2.2, area: true },
    ],
    tooltip: r => [
      { label: "Sahm Indicator", color: cRose, text: `${fmtNum(r.sahm, 2)} pp` },
      { label: "U-3 3M Avg", color: cBlue, text: `${fmtNum(r.unrate_ma3, 2)}%` },
      { label: "Threshold", color: cAmber, text: "0.50 pp" },
    ],
  });

  drawChart("chart-wages", {
    rows: DATA.series.wages.filter(r => r.yoy_pct !== null || r.ann_3m_pct !== null),
    leftKeys: ["yoy_pct", "ann_3m_pct"],
    leftOpts: { includeZero: false },
    leftTickFmt: v => `${fmtNum(v, 1)}%`,
    refLines: [{ value: 3.5, color: cAxis, width: 1.1, dash: "4,4" }],
    lines: [
      { key: "yoy_pct", color: cEmerald, width: 2.3 },
      { key: "ann_3m_pct", color: cCyan, width: 1.8 },
    ],
    tooltip: r => [
      { label: "AHE Level", color: cSlate, text: `$${fmtNum(r.ahe, 2)}/hr` },
      { label: "YoY %", color: cEmerald, text: `${fmtNum(r.yoy_pct, 2)}%` },
      { label: "3M Annualized", color: cCyan, text: `${fmtNum(r.ann_3m_pct, 2)}%` },
      { label: "MoM %", color: cAmber, text: `${fmtSigned(r.mom_pct, 2)}%` },
    ],
  });

  drawChart("chart-jolts", {
    rows: DATA.series.jolts,
    leftKeys: ["vu_ratio"],
    leftOpts: { nonNegative: true, maxCeil: 1.2 },
    leftTickFmt: v => `${fmtNum(v, 2)}x`,
    rightAxis: {
      keys: ["quits_rate"],
      opts: { nonNegative: true },
      tickFmt: v => `${fmtNum(v, 1)}%`,
    },
    refLines: [{ value: 1.0, color: cSlate, width: 1.2, dash: "4,4", axis: "left" }],
    lines: [
      { key: "vu_ratio", color: cAmber, width: 2.3, axis: "left" },
      { key: "quits_rate", color: cCyan, width: 2.0, axis: "right" },
    ],
    tooltip: r => [
      { label: "V/U Ratio", color: cAmber, text: `${fmtNum(r.vu_ratio, 2)}x` },
      { label: "Quits Rate", color: cCyan, text: `${fmtNum(r.quits_rate, 1)}%` },
      { label: "Job Openings", color: cSlate, text: `${fmtNum(r.openings / 1000, 2)}M` },
    ],
  });

  drawChart("chart-supply", {
    rows: DATA.series.unemployment,
    leftKeys: ["epop_25_54"],
    leftOpts: {},
    leftTickFmt: v => `${fmtNum(v, 1)}%`,
    rightAxis: {
      keys: ["civpart"],
      opts: {},
      tickFmt: v => `${fmtNum(v, 1)}%`,
    },
    lines: [
      { key: "epop_25_54", color: cEmerald, width: 2.3, axis: "left" },
      { key: "civpart", color: cBlue, width: 2.0, axis: "right" },
    ],
    tooltip: r => [
      { label: "Prime-Age EPOP (25–54)", color: cEmerald, text: `${fmtNum(r.epop_25_54, 1)}%` },
      { label: "Overall LFPR", color: cBlue, text: `${fmtNum(r.civpart, 1)}%` },
    ],
  });
}

function exportCsv() {
  // Combine monthly series by date for a clean analyst-friendly CSV export
  const byDate = new Map();
  const merge = (rows, mapper) => {
    for (const r of filterRows(rows)) {
      if (!byDate.has(r.date)) byDate.set(r.date, { date: r.date });
      Object.assign(byDate.get(r.date), mapper(r));
    }
  };
  merge(DATA.series.payrolls, r => ({
    payems_level: r.level, nfp_mom: r.total_mom, private_mom: r.private_mom,
    gov_mom: r.gov_mom, nfp_ma3: r.ma3, nfp_ma6: r.ma6, nfp_ma12: r.ma12,
  }));
  merge(DATA.series.unemployment, r => ({
    unrate: r.unrate, u6rate: r.u6rate, sahm_rule: r.sahm,
    civpart: r.civpart, epop_25_54: r.epop_25_54,
  }));
  merge(DATA.series.wages, r => ({
    ahe: r.ahe, ahe_mom_pct: r.mom_pct, ahe_3m_ann_pct: r.ann_3m_pct, ahe_yoy_pct: r.yoy_pct,
  }));
  merge(DATA.series.jolts, r => ({
    jolts_openings: r.openings, jolts_vu_ratio: r.vu_ratio, jolts_quits_rate: r.quits_rate,
  }));

  const cols = [
    "date","payems_level","nfp_mom","private_mom","gov_mom","nfp_ma3","nfp_ma6","nfp_ma12",
    "unrate","u6rate","sahm_rule","civpart","epop_25_54",
    "ahe","ahe_mom_pct","ahe_3m_ann_pct","ahe_yoy_pct",
    "jolts_openings","jolts_vu_ratio","jolts_quits_rate"
  ];
  const sorted = Array.from(byDate.values()).sort((a, b) => a.date.localeCompare(b.date));
  const lines = [cols.join(",")];
  for (const row of sorted) {
    lines.push(cols.map(c => (row[c] === undefined || row[c] === null) ? "" : row[c]).join(","));
  }
  const blob = new Blob([lines.join("\n") + "\n"], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `us_labour_market_${state.range.toLowerCase()}.csv`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

// Wire controls
document.getElementById("rangeGroup").addEventListener("click", evt => {
  const btn = evt.target.closest("button[data-range]");
  if (!btn) return;
  state.range = btn.dataset.range;
  document.querySelectorAll("#rangeGroup button").forEach(b => b.classList.toggle("active", b === btn));
  renderAllCharts();
});

document.getElementById("covidToggle").addEventListener("click", evt => {
  state.trimCovid = !state.trimCovid;
  const btn = evt.currentTarget;
  btn.classList.toggle("active", state.trimCovid);
  btn.textContent = `Trim 2020 COVID Scale: ${state.trimCovid ? "ON" : "OFF"}`;
  renderAllCharts();
});

document.getElementById("themeToggle").addEventListener("click", () => {
  state.theme = state.theme === "dark" ? "light" : "dark";
  applyTheme();
  renderAllCharts();
});

document.getElementById("csvExport").addEventListener("click", exportCsv);

let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(renderAllCharts, 120);
});

applyTheme();
renderHeaderAndKpis();
renderAllCharts();
</script>
</body>
</html>
"""


def render_html(dataset: Dict) -> str:
    payload = json.dumps(dataset, separators=(",", ":"), ensure_ascii=False)
    # Prevent accidental </script> termination inside embedded JSON
    payload = payload.replace("</", "<\\/")
    return HTML_TEMPLATE.replace("__LABOUR_DATA_JSON__", payload)


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch FRED labour data and build US Labour Market Monitor.")
    parser.add_argument("--start-date", default=START_DATE, help="FRED observation start date (YYYY-MM-DD)")
    parser.add_argument("--out-dir", default=".", help="Output directory (default: current directory)")
    parser.add_argument("--timeout", type=int, default=30, help="Per-series HTTP timeout in seconds")
    parser.add_argument(
        "--fred-api-key",
        default=os.environ.get("FRED_API_KEY", "").strip(),
        help="Official FRED API key (defaults to FRED_API_KEY env var; falls back to fredgraph.csv if unset)",
    )
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    data_dir = out_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    api_key = (args.fred_api_key or "").strip()
    source_mode = (
        "official FRED API (with fredgraph.csv fallback)"
        if api_key
        else "fredgraph.csv (no FRED_API_KEY configured)"
    )

    raw: Dict[str, List[Tuple[str, float]]] = {}
    transports: Dict[str, str] = {}

    print(f"Fetching {len(SERIES_META)} FRED series from {args.start_date} via {source_mode}...")
    for sid in SERIES_META:
        rows, transport = fetch_series(
            sid, start_date=args.start_date, timeout=args.timeout, api_key=api_key
        )
        raw[sid] = rows
        transports[sid] = transport
        print(f"  [OK] {sid:<14} {len(rows):>4} obs  ({rows[0][0]} .. {rows[-1][0]})  via {transport}")

    dataset = build_dataset(raw, transports)

    json_path = data_dir / "labour_data.json"
    json_path.write_text(json.dumps(dataset, indent=2) + "\n", encoding="utf-8")

    html = render_html(dataset)
    index_path = out_dir / "index.html"
    dash_path = out_dir / "us_labour_market_dashboard.html"
    index_path.write_text(html, encoding="utf-8")
    dash_path.write_text(html, encoding="utf-8")

    cc = dataset["meta"]["ic4wsa_cross_check"]
    print("\nBuild complete:")
    print(f"  - {json_path} ({json_path.stat().st_size:,} bytes)")
    print(f"  - {index_path} ({index_path.stat().st_size:,} bytes)")
    print(f"  - {dash_path} ({dash_path.stat().st_size:,} bytes)")
    print(
        f"  - IC4WSA cross-check: {cc['matched_weeks']} matched weeks, "
        f"max abs diff = {cc['max_abs_diff']}, latest diff = {cc['latest']['diff']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
