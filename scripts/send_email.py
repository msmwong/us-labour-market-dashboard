#!/usr/bin/env python3
"""
Zero-dependency weekly email sender for US Labour Market Monitor.

Reads data/labour_data.json, builds an inline HTML + plain-text KPI digest,
attaches the self-contained us_labour_market_dashboard.html, and sends via SMTP
(SSL on port 465 or STARTTLS on port 587).
"""

from __future__ import annotations

import argparse
import json
import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List, Optional


DEFAULT_DASHBOARD_URL = "https://msmwong.github.io/us-labour-market-dashboard/"


def fmt_num(val: Optional[float], dec: int = 1, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{val:,.{dec}f}{suffix}"


def fmt_signed(val: Optional[float], dec: int = 0, suffix: str = "") -> str:
    if val is None:
        return "—"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:,.{dec}f}{suffix}"


def build_kpi_rows(summary: Dict[str, Any]) -> List[Dict[str, str]]:
    nfp = summary["nfp"]
    ic = summary["initial_claims"]
    cc = summary["continued_claims"]
    unemp = summary["unemployment"]
    sahm = summary["sahm"]
    wages = summary["wages"]
    jolts = summary["jolts"]
    part = summary["participation"]

    sahm_badge = "TRIGGERED (>= 0.50)" if sahm.get("triggered") else "Below 0.50"

    return [
        {
            "metric": "Nonfarm Payrolls (MoM)",
            "date": nfp.get("date") or "—",
            "latest": f"{fmt_signed(nfp.get('total_mom'), 0)}k",
            "detail": (
                f"3M Avg: {fmt_signed(nfp.get('ma3'), 0)}k · "
                f"Priv {fmt_signed(nfp.get('private_mom'), 0)}k / "
                f"Gov {fmt_signed(nfp.get('gov_mom'), 0)}k"
            ),
        },
        {
            "metric": "Initial Jobless Claims",
            "date": ic.get("date") or "—",
            "latest": f"{fmt_num((ic.get('icsa') or 0) / 1000, 1)}k" if ic.get("icsa") is not None else "—",
            "detail": (
                f"4W MA: {fmt_num((ic.get('ma4_calc') or 0) / 1000, 1)}k "
                f"(FRED IC4WSA: {fmt_num((ic.get('ic4wsa') or 0) / 1000, 1)}k)"
            ),
        },
        {
            "metric": "Continued Claims",
            "date": cc.get("date") or "—",
            "latest": f"{fmt_num((cc.get('ccsa') or 0) / 1_000_000, 2)}M" if cc.get("ccsa") is not None else "—",
            "detail": f"4W MA: {fmt_num((cc.get('ma4') or 0) / 1_000_000, 2)}M",
        },
        {
            "metric": "Unemployment Rate (U-3)",
            "date": unemp.get("date") or "—",
            "latest": fmt_num(unemp.get("unrate"), 1, "%"),
            "detail": f"U-6: {fmt_num(unemp.get('u6rate'), 1, '%')} · Spread: {fmt_num(unemp.get('spread'), 1, ' pp')}",
        },
        {
            "metric": "Sahm Rule Indicator",
            "date": sahm.get("date") or "—",
            "latest": fmt_num(sahm.get("value"), 2, " pp"),
            "detail": f"Status: {sahm_badge} · Prior: {fmt_num(sahm.get('prev_value'), 2, ' pp')}",
        },
        {
            "metric": "Avg Hourly Earnings",
            "date": wages.get("date") or "—",
            "latest": f"{fmt_num(wages.get('yoy_pct'), 2, '%')} YoY",
            "detail": (
                f"3M Ann: {fmt_num(wages.get('ann_3m_pct'), 2, '%')} · "
                f"MoM: {fmt_signed(wages.get('mom_pct'), 2, '%')} · "
                f"${fmt_num(wages.get('ahe'), 2)}/hr"
            ),
        },
        {
            "metric": "JOLTS V/U Ratio",
            "date": jolts.get("date") or "—",
            "latest": fmt_num(jolts.get("vu_ratio"), 2, "x"),
            "detail": (
                f"Openings: {fmt_num((jolts.get('openings') or 0) / 1000, 2)}M · "
                f"Quits Rate: {fmt_num(jolts.get('quits_rate'), 1, '%')}"
            ),
        },
        {
            "metric": "Prime-Age EPOP (25–54)",
            "date": part.get("date") or "—",
            "latest": fmt_num(part.get("epop_25_54"), 1, "%"),
            "detail": f"Overall LFPR: {fmt_num(part.get('civpart'), 1, '%')}",
        },
    ]


def build_message(
    dataset: Dict[str, Any],
    sender: str,
    recipients: List[str],
    dashboard_url: str,
    attachment_path: Optional[Path],
) -> EmailMessage:
    meta = dataset["meta"]
    summary = dataset["summary"]
    rows = build_kpi_rows(summary)
    gen_date = meta["generated_at_utc"].split("T")[0]
    nfp_val = fmt_signed(summary["nfp"].get("total_mom"), 0) + "k"
    u3_val = fmt_num(summary["unemployment"].get("unrate"), 1, "%")

    subject = f"US Labour Market Monitor ({gen_date}) — NFP {nfp_val}, U-3 {u3_val}"

    # Plain-text version
    text_lines = [
        f"US Labour Market Monitor — Weekly FRED Update ({meta['generated_at_utc']})",
        f"Live Dashboard: {dashboard_url}",
        "",
    ]
    for r in rows:
        text_lines.append(f"- {r['metric']} ({r['date']}): {r['latest']} | {r['detail']}")
    cc = meta.get("ic4wsa_cross_check", {})
    if cc:
        text_lines.extend(
            [
                "",
                f"IC4WSA Cross-Check: {cc.get('matched_weeks')} matched weeks, "
                f"latest diff = {cc.get('latest', {}).get('diff')}",
            ]
        )
    if attachment_path and attachment_path.exists():
        text_lines.append(f"\nAttached: {attachment_path.name} (self-contained offline HTML dashboard)")

    # Inline HTML version
    tr_html = "\n".join(
        f"""
        <tr>
          <td style="padding:10px 12px;border-bottom:1px solid #e2e8f0;font-weight:600;color:#0f172a;">{r['metric']}</td>
          <td style="padding:10px 12px;border-bottom:1px solid #e2e8f0;color:#64748b;font-size:13px;white-space:nowrap;">{r['date']}</td>
          <td style="padding:10px 12px;border-bottom:1px solid #e2e8f0;font-weight:700;color:#0284c7;white-space:nowrap;">{r['latest']}</td>
          <td style="padding:10px 12px;border-bottom:1px solid #e2e8f0;color:#475569;font-size:13px;">{r['detail']}</td>
        </tr>
        """
        for r in rows
    )

    attach_note = (
        f"The self-contained offline dashboard (<code>{attachment_path.name}</code>) is attached to this email."
        if (attachment_path and attachment_path.exists())
        else ""
    )

    html_body = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:0;background:#f4f6fa;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#0f172a;">
  <div style="max-width:740px;margin:24px auto;background:#ffffff;border:1px solid #dce3ee;border-radius:12px;overflow:hidden;">
    <div style="background:#0f172a;color:#ffffff;padding:20px 24px;">
      <div style="font-size:12px;letter-spacing:0.08em;text-transform:uppercase;color:#38bdf8;font-weight:700;">FRED Live Weekly Digest</div>
      <h1 style="margin:6px 0 4px;font-size:22px;font-weight:700;">US Labour Market Monitor</h1>
      <div style="font-size:13px;color:#94a3b8;">Updated {meta['generated_at_utc'].replace('T', ' ').replace('Z', ' UTC')}</div>
    </div>
    <div style="padding:20px 24px;">
      <p style="margin:0 0 16px;font-size:14px;color:#334155;">
        Here is your weekly snapshot of US labour market conditions sourced from Federal Reserve Economic Data (FRED).
      </p>
      <p style="margin:0 0 20px;">
        <a href="{dashboard_url}" style="display:inline-block;background:#0284c7;color:#ffffff;text-decoration:none;font-weight:600;font-size:14px;padding:10px 16px;border-radius:8px;">
          Open Live Interactive Dashboard &rarr;
        </a>
      </p>
      <table style="width:100%;border-collapse:collapse;font-size:14px;">
        <thead>
          <tr style="background:#f8fafc;text-align:left;">
            <th style="padding:10px 12px;border-bottom:2px solid #cbd5e1;color:#475569;font-size:12px;text-transform:uppercase;">Indicator</th>
            <th style="padding:10px 12px;border-bottom:2px solid #cbd5e1;color:#475569;font-size:12px;text-transform:uppercase;">As Of</th>
            <th style="padding:10px 12px;border-bottom:2px solid #cbd5e1;color:#475569;font-size:12px;text-transform:uppercase;">Latest</th>
            <th style="padding:10px 12px;border-bottom:2px solid #cbd5e1;color:#475569;font-size:12px;text-transform:uppercase;">Context</th>
          </tr>
        </thead>
        <tbody>
          {tr_html}
        </tbody>
      </table>
      <p style="margin:18px 0 0;font-size:12px;color:#64748b;">
        {attach_note} Source: Federal Reserve Bank of St. Louis (FRED).
      </p>
    </div>
  </div>
</body>
</html>
"""

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.set_content("\n".join(text_lines))
    msg.add_alternative(html_body, subtype="html")

    if attachment_path and attachment_path.exists():
        msg.add_attachment(
            attachment_path.read_bytes(),
            maintype="text",
            subtype="html",
            filename=attachment_path.name,
        )

    return msg


def send_via_smtp(msg: EmailMessage, host: str, port: int, user: str, password: str) -> None:
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=30) as server:
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(user, password)
            server.send_message(msg)


def main() -> int:
    parser = argparse.ArgumentParser(description="Send weekly US Labour Market Monitor email digest via SMTP.")
    parser.add_argument("--data", default="data/labour_data.json", help="Path to labour_data.json")
    parser.add_argument(
        "--attach",
        default="us_labour_market_dashboard.html",
        help="Path to HTML dashboard to attach (pass empty string to omit)",
    )
    parser.add_argument("--no-attach", action="store_true", help="Do not attach the HTML file")
    parser.add_argument("--dry-run", action="store_true", help="Build email and print summary without sending")
    parser.add_argument(
        "--skip-if-unconfigured",
        action="store_true",
        help="Exit 0 gracefully if SMTP_USER / SMTP_PASS / EMAIL_TO env vars are not set",
    )
    args = parser.parse_args()

    data_path = Path(args.data)
    if not data_path.exists():
        print(f"Error: {data_path} not found. Run update_dashboard.py first.", file=sys.stderr)
        return 1

    dataset = json.loads(data_path.read_text(encoding="utf-8"))

    smtp_host = os.environ.get("SMTP_HOST", "").strip() or "smtp.gmail.com"
    smtp_port_raw = os.environ.get("SMTP_PORT", "").strip() or "465"
    smtp_port = int(smtp_port_raw)
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_pass = os.environ.get("SMTP_PASS", "").strip()
    email_to_raw = os.environ.get("EMAIL_TO", "").strip()
    email_from = os.environ.get("EMAIL_FROM", "").strip() or smtp_user or "noreply@example.com"
    dashboard_url = os.environ.get("DASHBOARD_URL", "").strip() or DEFAULT_DASHBOARD_URL

    recipients = [addr.strip() for addr in email_to_raw.split(",") if addr.strip()]
    attachment_path = None if (args.no_attach or not args.attach) else Path(args.attach)

    if args.dry_run:
        msg = build_message(
            dataset=dataset,
            sender=email_from,
            recipients=recipients or ["dry-run@example.com"],
            dashboard_url=dashboard_url,
            attachment_path=attachment_path,
        )
        print(f"[dry-run] Subject:    {msg['Subject']}")
        print(f"[dry-run] From:       {msg['From']}")
        print(f"[dry-run] To:         {msg['To']}")
        print(f"[dry-run] SMTP:       {smtp_host}:{smtp_port}")
        print(f"[dry-run] Attachment: {attachment_path if (attachment_path and attachment_path.exists()) else 'none'}")
        print(f"[dry-run] Total size: {len(msg.as_bytes()):,} bytes")
        return 0

    missing = [
        name
        for name, val in (("SMTP_USER", smtp_user), ("SMTP_PASS", smtp_pass), ("EMAIL_TO", email_to_raw))
        if not val
    ]
    if missing:
        msg_txt = f"Email delivery skipped: missing environment variable(s): {', '.join(missing)}."
        if args.skip_if_unconfigured:
            print(msg_txt)
            return 0
        print(f"Error: {msg_txt}", file=sys.stderr)
        return 1

    msg = build_message(
        dataset=dataset,
        sender=email_from,
        recipients=recipients,
        dashboard_url=dashboard_url,
        attachment_path=attachment_path,
    )
    send_via_smtp(msg, host=smtp_host, port=smtp_port, user=smtp_user, password=smtp_pass)
    print(f"Sent weekly dashboard email to {', '.join(recipients)} via {smtp_host}:{smtp_port} ({len(msg.as_bytes()):,} bytes).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
