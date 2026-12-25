import os
import smtplib
from email.message import EmailMessage
from html import escape


def send(subject, text, html=None):
    user, pw = os.environ.get("EMAIL_USER"), os.environ.get("EMAIL_APP_PASSWORD")
    to = os.environ.get("EMAIL_TO") or user
    if not user or not pw:
        raise RuntimeError("Email is not set up: add the EMAIL_USER and EMAIL_APP_PASSWORD secrets.")
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = subject, user, to
    m.set_content(text)
    if html:
        m.add_alternative(html, subtype="html")
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    with smtplib.SMTP_SSL(host, 465, timeout=60) as s:
        s.login(user, pw.replace(" ", ""))
        s.send_message(m)


def _f(v, suffix=""):
    return "n/a" if v is None else f"{v:,.1f}{suffix}"


def _own(o):
    if not o:
        return "FII/DII: no comparison available"
    return (f"FII {o['fii']:.2f}% ({o['fii_chg']:+.2f} points) | DII {o['dii']:.2f}% ({o['dii_chg']:+.2f} points) | "
            f"quarter ended {o['quarter']}")


def alert_email(alerts, dashboard_url, as_of, passing, notes):
    n = len({a["symbol"] for a in alerts})
    subject = f"Stock alert: {n} {'stock' if n == 1 else 'stocks'} triggered ({as_of})"
    text, rows = [], []
    for a in alerts:
        m = a["metrics"]
        figures = (f"Mcap ₹{m['market_cap_cr'] or 0:,.0f} cr | PEG {_f(m['peg'])} | ROE {_f(m['roe'], '%')} | "
                   f"ROCE {_f(m['roce'], '%')} | Sales {_f(m['sales_growth_yoy'], '%')} | "
                   f"Profit {_f(m['profit_growth_yoy'], '%')}")
        own = _own(a.get("own"))
        when = f"filed {a['date']}" if a.get("filing") else f"on {a['date']}"
        flags = f"Check: {'; '.join(a['flags'])}" if a["flags"] else ""
        text.append(f"{a['name']} ({a['symbol']})  ₹{a['close']:,.2f}\n  "
                    f"{'; '.join(a['labels'])}, {when}\n  {figures}\n  {own}\n  {flags}".rstrip())
        rows.append(
            "<tr><td style='padding:12px 0;border-bottom:1px solid #ddd'>"
            f"<b>{escape(a['name'])}</b> ({escape(a['symbol'])}) &nbsp; ₹{a['close']:,.2f}<br>"
            f"<span style='color:#0b6b57'><b>{escape('; '.join(a['labels']))}</b></span> {when}<br>"
            f"<span style='color:#555;font-size:13px'>{escape(figures)}<br>{escape(own)}</span>"
            + (f"<br><span style='color:#9a4b00;font-size:13px'>{escape(flags)}</span>" if flags else "")
            + "</td></tr>")
    foot = (f"{passing} stocks currently pass your fundamental filter. Prices and accounts are from Yahoo Finance and FII/DII stakes from NSE filings; "
            "check them against the filings before acting. A trigger is not a buy recommendation.")
    extra = " ".join(notes)
    link = f"\nDashboard: {dashboard_url}" if dashboard_url else ""
    html = (f"<div style='font-family:Arial,sans-serif;max-width:640px'><table width='100%'>{''.join(rows)}</table>"
            + (f"<p><a href='{escape(dashboard_url)}'>Open the dashboard</a></p>" if dashboard_url else "")
            + f"<p style='color:#555;font-size:13px'>{escape(foot)} {escape(extra)}</p></div>")
    return subject, "\n\n".join(text) + f"\n\n{foot} {extra}{link}\n", html
