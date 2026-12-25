"""Extra facts for the alert email. Everything here is optional: if a source does
not answer, the email says so and still goes out."""
import calendar
import datetime as dt
import json
import time

import pandas as pd
import yfinance as yf

from . import data, engine, holdings


def fetch_nifty(last_session):
    """[(date, close)] for the Nifty 50 up to the last session."""
    t = yf.Ticker("^NSEI")
    h = t.history(period="2y", auto_adjust=False)["Close"].dropna()
    out = {d.strftime("%Y-%m-%d"): float(v) for d, v in h.items()}
    meta = t.history_metadata or {}
    if meta.get("regularMarketTime") and meta.get("regularMarketPrice"):   # history can lag, as for shares
        when = pd.Timestamp(meta["regularMarketTime"])
        when = when.tz_localize("UTC") if when.tzinfo is None else when
        out.setdefault(when.tz_convert(data.IST).strftime("%Y-%m-%d"), float(meta["regularMarketPrice"]))
    return sorted((d, v) for d, v in out.items() if d <= last_session)


def months_back(day, n):
    y, m = divmod(day.year * 12 + day.month - 1 - n, 12)
    return dt.date(y, m + 1, min(day.day, calendar.monthrange(y, m + 1)[1]))


def price_return(series, months):
    """% change from the last close on or before the date this many months ago."""
    if not series:
        return None
    start = months_back(dt.date.fromisoformat(series[-1][0]), months).isoformat()
    before = [v for d, v in series if d <= start]
    return (series[-1][1] / before[-1] - 1) * 100 if before and before[-1] else None


def quarter_growth(income):
    """Latest quarter against the same quarter a year earlier, from Yahoo's table."""
    if income is None or income.empty:
        return None
    def value(names, d):
        for n in names:
            if n in income.index:
                v = data._clean(income.at[n, d])
                if v is not None:
                    return v
        return None
    names = {"sales": data.INCOME["sales"],
             "profit": data.INCOME["profit"] + ["NetIncomeFromContinuingOperationNetMinorityInterest"]}
    dates = sorted((d for d in income.columns if value(names["sales"], d) is not None or value(names["profit"], d) is not None), reverse=True)
    if not dates:
        return None
    now = dates[0]
    ago = next((d for d in income.columns if 350 <= (now - d).days <= 380), None)
    out = {"quarter": now.strftime("%Y-%m-%d")}
    for k, n in names.items():
        out[k] = value(n, now)
        out[k + "_growth"] = engine._growth(out[k], value(n, ago)) if ago is not None else None
        out[k + "_ago"] = value(n, ago) if ago is not None else None
    return out


def results_dates(today):
    """{symbol: date} of announced board meetings for results, from NSE."""
    rows = json.loads(holdings._get("https://www.nseindia.com/api/event-calendar?index=equities"))
    out = {}
    for r in rows if isinstance(rows, list) else rows.get("data", []):
        if "result" in f"{r.get('purpose', '')} {r.get('bm_desc', '')}".lower():
            try:
                d = holdings._day(r["date"])
            except (KeyError, ValueError):
                continue
            if d >= today and (r.get("symbol") not in out or d < out[r["symbol"]]):
                out[r["symbol"]] = d
    return out


def results_deadline(today):
    """Last date allowed for the next results: 45 days after a quarter, 60 after the year end."""
    q = holdings.previous_quarter(today)
    due = q + dt.timedelta(days=60 if q.month == 3 else 45)
    if due < today:
        m = q.month + 3
        q = dt.date(q.year + (m > 12), (m - 1) % 12 + 1, calendar.monthrange(q.year + (m > 12), (m - 1) % 12 + 1)[1])
        due = q + dt.timedelta(days=60 if q.month == 3 else 45)
    return due


def _try(what, fn):
    try:
        return fn()
    except Exception as e:
        print(f"  {what}: {type(e).__name__}: {e}")
        return None


def gather(alerts, universe, last_session, today):
    """Downloads for the companies in this email only."""
    out = {"nifty": _try("Nifty", lambda: fetch_nifty(last_session)) or [],
           "results": _try("Results dates", lambda: results_dates(today)) or {}, "quarters": {}}
    for sym in {a["symbol"] for a in alerts}:
        t = yf.Ticker(universe[sym]["ticker"])
        out["quarters"][sym] = _try(f"{sym} quarter", lambda: quarter_growth(t.get_income_stmt(pretty=False, freq="quarterly")))
        time.sleep(data.PAUSE)
    return out


def facts(cfg, sym, stock, quote, price, dates, got, earlier, today):
    """[(heading, [(name, value)])] for one company."""
    pct = lambda v, d=1: "not available" if v is None else f"{v:+.{d}f}%"
    num = lambda v: "not available" if v is None else f"{v:,.2f}"
    series = [(d, c) for d, c in zip(dates, stock["close"]) if c is not None]
    closes = [c for _, c in series]
    year = [c for d, c in series if d > months_back(dt.date.fromisoformat(dates[-1]), 12).isoformat()]
    high = max([quote.get("high52") or max(year), price])
    low = min([quote.get("low52") or min(year), price])
    returns = []
    for label, m in (("1 month", 1), ("6 months", 6), ("1 year", 12)):
        mine, index = price_return(series, m), price_return(got["nifty"], m)
        returns.append((f"Return, {label}", "listed too recently" if mine is None else
                        pct(mine) + (f" (Nifty {pct(index)})" if index is not None else "")))
    m, o, q = stock["metrics"], stock.get("own"), got["quarters"].get(sym)
    price_rows = [("52-week high", f"₹{engine.inr(high, 2)} (now {(1 - price / high) * 100:.1f}% below)"),
                  ("52-week low", f"₹{engine.inr(low, 2)} (now {(price / low - 1) * 100:.1f}% above)")] + returns
    out = [("Price", price_rows), ("Valuation and debt", [("P/E", num(m["pe"])), ("Debt to equity", num(m["debt_equity"]))])]

    if q:
        def line(k):
            if q[k] is None:
                return "not available"
            unit = "₹" if stock.get("currency", "INR") == "INR" else stock["currency"] + " "
            g, ago = q[k + "_growth"], q[k + "_ago"]
            tail = f" ({pct(g)} on a year ago)" if g is not None else " (a loss a year ago)" if ago is not None else " (year-ago figure not available)"
            return f"{unit}{engine.inr(q[k] / 1e7)} cr{tail}"
        name = dt.date.fromisoformat(q["quarter"]).strftime("%b %Y")
        out.append((f"Latest quarter ({name})", [("Sales", line("sales")), ("Net profit", line("profit"))]))
    else:
        out.append(("Latest quarter", [("Results", "not available")]))

    if o:
        rows = [(n, f"{o[k]:.2f}% ({o[k + '_chg']:+.2f} points)") for n, k in (("FII", "fii"), ("DII", "dii"))]
        if o.get("promoter") is not None:
            change = "" if o.get("promoter_chg") is None else f" ({o['promoter_chg']:+.2f} points)"
            rows.append(("Promoters", "no promoter holding" if o["promoter"] == 0 else f"{o['promoter']:.2f}%{change}"))
            if o["promoter"]:
                rows.append(("Promoter shares pledged", "none" if not o["pledge"] else f"{o['pledge']:.2f}% of their holding"))
        out.append((f"Ownership (quarter ended {o['quarter']})", rows))
    else:
        out.append(("Ownership", [("FII, DII and promoters", "two quarters not available to compare")]))

    vol = [v for v, c in zip(stock["vol"], stock["close"]) if c is not None]
    t = next((x for x in cfg["technical"] if x["type"] == "volume_surge"), {"recent": 5, "base": 90})
    r, b = int(t["recent"]), int(t["base"])
    new, old = [v for v in vol[-r:] if v is not None], [v for v in vol[-r - b:-r] if v is not None]
    ratio = (sum(new) / len(new)) / (sum(old) / len(old)) if len(vol) >= r + b and new and old and sum(old) else None
    rsi = engine.rsi(closes, 14)[-1]
    rows = [("RSI (14)", "not available" if rsi is None else f"{rsi:.1f}")]
    for n in (50, 200):
        avg = engine.sma(closes, n)[-1]
        rows.append((f"{n} DMA", "listed too recently" if avg is None else f"₹{engine.inr(avg, 2)} (price {abs(closes[-1] / avg - 1) * 100:.1f}% {'above' if closes[-1] >= avg else 'below'})"))
    rows.append((f"Volume, last {r} days", "not available" if ratio is None else f"{ratio:.1f}x the previous {b}-day average"))
    out.append(("Signal strength", rows))

    meet = got["results"].get(sym)
    out.append(("What else to know", [
        ("Next results", f"{meet:%d %b %Y}" if meet else f"date not announced (due by {results_deadline(today):%d %b %Y})"),
        ("Earlier alerts", "; ".join(earlier) if earlier else "none")]))
    return out
