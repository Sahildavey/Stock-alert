import os
import smtplib
from email.message import EmailMessage
from html import escape

from .engine import inr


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


def _met(c):
    gaps = sum(value == "not available" for _, value, _ in c["rules"])
    return "all met" if not gaps else f"{len(c['rules']) - gaps} met, {gaps} could not be checked"


def _group(alerts):
    """One block per company, even when several triggers fired."""
    out = {}
    for a in alerts:
        g = out.setdefault(a["symbol"], {**a, "why": []})
        when = a.get("when") or (f"filed {a['date']}" if a.get("filing") else a["date"])
        g["why"] += [f"{label} ({when})" for label in a["labels"]]
    return list(out.values())


def alert_email(alerts, dashboard_url, as_of, passing, notes):
    companies = _group(alerts)
    n = len(companies)
    names = ", ".join(c["symbol"] for c in companies[:4]) + (f" and {n - 4} more" if n > 4 else "")
    subject = f"Stock alert: {names} ({as_of})"
    text, blocks = [], []
    grey = "color:#5c6863;font-size:13px"
    for c in companies:
        p = c.get("profile") or {}
        kind = " | ".join(x for x in (p.get("industry"), p.get("sector")) if x) or "Industry not available"
        about = p.get("about") or "Description not available."
        price = f"₹{inr(c['price'], 2)}"
        move = "" if c.get("day_change") is None else f" ({c['day_change']:+.2f}% on the day)"
        flags = "; ".join(c["flags"])
        text.append("\n".join(
            [f"{c['name']} ({c['symbol']})", kind, "", about, "", f"Last traded price: {price}{move}, {c['price_at']}", "", "Why you got this alert:"]
            + [f"  - {w}" for w in c["why"]] + ["", f"Your fundamental rules ({_met(c)}):"]
            + [f"  - {name}: {value} (rule: {rule})" for name, value, rule in c["rules"]]
            + [line for head, items in c["facts"] for line in ["", f"{head}:"] + [f"  - {k}: {v}" for k, v in items]] + (["", "Company announcements, last 60 days:"] if c.get("news") else [])
            + [line for x in c.get("news", []) for line in
               [f"  - {x['date']}: {x['text']}"] + ([f"    From the filing: \"{x['quote']}\""] if x["quote"] else []) + ([f"    {x['url']}"] if x["url"] else [])]
            + ([f"Check: {flags}"] if flags else [])))
        cell = "padding:4px 0;border-top:1px solid #e6eae6;font-size:14px"
        rows = "".join(f"<tr><td style='{cell}'>{escape(name)}</td><td align='right' style='{cell}'><b>{escape(value)}</b></td>"
                       f"<td align='right' style='{cell};color:#5c6863'>{escape(rule)}</td></tr>" for name, value, rule in c["rules"])
        blocks.append(
            "<div style='border:1px solid #d9ded9;border-radius:8px;padding:16px;margin:0 0 16px'>"
            f"<div style='font-size:18px'><b>{escape(c['name'])}</b> ({escape(c['symbol'])})</div>"
            f"<div style='color:#0b6b57;font-size:14px'>{escape(kind)}</div>"
            f"<p style='margin:10px 0;font-size:14px'>{escape(about)}</p>"
            f"<div style='font-size:20px'><b>{price}</b><span style='{grey}'>{escape(move)}</span></div>"
            f"<div style='{grey}'>Last traded price, {escape(c['price_at'])}</div>"
            "<div style='background:#e4efeb;border-radius:6px;padding:10px 12px;margin:12px 0'><b>Why you got this alert</b>"
            + "".join(f"<div style='font-size:14px'>{escape(w)}</div>" for w in c["why"]) + "</div>"
            f"<table width='100%' cellspacing='0' cellpadding='0'><tr><td style='font-size:13px'><b>Your rules, {_met(c)}</b></td>"
            f"<td align='right' style='{grey}'>Now</td><td align='right' style='{grey}'>Rule</td></tr>{rows}</table>"
            + "".join(
                f"<div style='font-size:13px;margin:14px 0 2px'><b>{escape(head)}</b></div><table width='100%' cellspacing='0' cellpadding='0'>"
                + "".join(f"<tr><td style='{cell}'>{escape(k)}</td><td align='right' style='{cell}'>{escape(v)}</td></tr>" for k, v in items)
                + "</table>" for head, items in c["facts"])
            + ("<div style='font-size:13px;margin:14px 0 2px'><b>Company announcements, last 60 days</b></div>" if c.get("news") else "")
            + "".join(f"<div style='{cell}'>{escape(x['date'])}: {escape(x['text'])}"
                      + (f"<div style='{grey}'>From the filing: &ldquo;{escape(x['quote'])}&rdquo;</div>" if x["quote"] else "")
                      + (f"<a href='{escape(x['url'])}' style='font-size:13px'>Open the filing</a>" if x["url"] else "") + "</div>" for x in c.get("news", []))
            + (f"<p style='margin:8px 0 0;color:#8f4700;font-size:13px'><b>Check:</b> {escape(flags)}</p>" if flags else "")
            + "</div>")
    foot = (f"{passing} stocks currently pass your fundamental filter. Prices, accounts and descriptions are from Yahoo Finance, "
            "and shareholding, announcements and results dates from NSE; check them before acting. A trigger is not a buy recommendation.")
    extra = " ".join(notes)
    link = f"<p><a href='{escape(dashboard_url)}'>Open the dashboard</a></p>" if dashboard_url else ""
    html = ("<div style='font-family:Arial,sans-serif;color:#17201d;max-width:600px;margin:0 auto'>"
            f"{''.join(blocks)}{link}<p style='{grey}'>{escape(foot)} {escape(extra)}</p></div>")
    line = "\n\n" + "-" * 40 + "\n\n"
    return subject, line.join(text) + f"{line}{foot} {extra}" + (f"\nDashboard: {dashboard_url}" if dashboard_url else "") + "\n", html
