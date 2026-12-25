"""Extra facts for the alert email. Everything here is optional: if a source does
not answer, the email says so and still goes out."""
import calendar
import datetime as dt
import json
import time

import pandas as pd
import yfinance as yf
from yfinance.config import YfConfig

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


def _cash_flow(table):
    out = {}
    for name in ("CashFlowFromContinuingOperatingActivities", "OperatingCashFlow"):    # the second wins
        if name in table.index:
            for d, v in table.loc[name].items():
                if data._clean(v) is not None:
                    out[d.strftime("%Y-%m-%d")] = data._clean(v)
    return out


def _progress(table):
    """[[date, capital work-in-progress, net fixed assets]], newest first."""
    out = []
    if table is not None and not table.empty and "NetPPE" in table.index:
        for d in sorted(table.columns, reverse=True):
            w = data._clean(table.at["ConstructionInProgress", d]) if "ConstructionInProgress" in table.index else None
            n = data._clean(table.at["NetPPE", d])
            if w is not None and n:
                out.append([d.strftime("%Y-%m-%d"), w, n])
    return out


def cwip_change(rows, today):
    """Newest balance sheet against the one a year before, or six months if that is missing."""
    if not rows or (today - dt.date.fromisoformat(rows[0][0])).days > 260:
        return None
    day, now, assets = rows[0]
    gap = lambda r: (dt.date.fromisoformat(day) - dt.date.fromisoformat(r[0])).days
    for months, lo, hi in ((12, 350, 380), (6, 170, 200)):
        then = next((r for r in rows[1:] if lo <= gap(r) <= hi and r[1] > 0), None)
        if then:
            return {"date": day, "now": now, "then": then[1], "months": months,
                    "rise": round((now / then[1] - 1) * 100, 1), "share": round(now / assets * 100, 1)}
    return None


def refresh_extended(cache, ranked, universe, today, limit=150):
    """Cash flow and latest quarter. ranked: [(symbol, rules it misses)], best first.
    Likely candidates are renewed every 3 days, the rest monthly."""
    age = lambda s: (today - dt.date.fromisoformat(cache[s]["checked"])).days if s in cache else 9999
    due = [s for s, misses in ranked if age(s) >= (3 if misses <= 1 else 30)
           or (misses <= 1 and "cwip" not in cache[s])]
    print(f"Quarterly and cash flow figures due: {len(due)}")
    was, failures = YfConfig.debug.hide_exceptions, 0
    YfConfig.debug.hide_exceptions = False
    try:
        for sym in due[:limit]:
            try:
                t = yf.Ticker(universe[sym]["ticker"])
                flow = t.get_cash_flow(pretty=False, freq="yearly")
                time.sleep(data.PAUSE)
                quarter = quarter_growth(t.get_income_stmt(pretty=False, freq="quarterly"))
                time.sleep(data.PAUSE)
                progress = _progress(t.get_balance_sheet(pretty=False, freq="quarterly"))
                time.sleep(data.PAUSE)
                flow = _cash_flow(flow) if flow is not None and not flow.empty else {}
                if not flow and not quarter:
                    raise ValueError("nothing returned")
                cache[sym] = {"checked": today.isoformat(), "cfo": flow or cache.get(sym, {}).get("cfo", {}),
                              "quarter": quarter or cache.get(sym, {}).get("quarter"),
                              "cwip": progress or cache.get(sym, {}).get("cwip", [])}
                failures = 0
            except Exception as e:
                failures += 1
                print(f"  {sym} extended: {type(e).__name__}: {e}")
                if failures >= 5:
                    print("  Stopping; the rest carry over to the next run")
                    break
    finally:
        YfConfig.debug.hide_exceptions = was
    return cache


def late_metrics(entry, years, today):
    """The three figures that come from refresh_extended."""
    out = {"q_sales_growth": None, "q_profit_growth": None, "cfo_pat_3y": None}
    q = entry.get("quarter")
    if q and (today - dt.date.fromisoformat(q["quarter"])).days <= 200:
        for k in ("sales", "profit"):
            g = q[k + "_growth"]
            out[f"q_{k}_growth"] = None if g is None else round(g, 2)
    flow = [entry.get("cfo", {}).get(y["fy_end"]) for y in years[:3]]
    profit = [y["profit"] for y in years[:3]]
    if len(flow) == 3 and None not in flow and None not in profit and sum(profit) > 0:
        out["cfo_pat_3y"] = round(sum(flow) / sum(profit) * 100, 2)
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


def gather(last_session, today):
    """Downloads needed only when an email is going out."""
    return {"nifty": _try("Nifty", lambda: fetch_nifty(last_session)) or [],
            "results": _try("Results dates", lambda: results_dates(today)) or {}}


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
    m, o, q = stock["metrics"], stock.get("own"), stock.get("quarter")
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

    w = stock.get("cwip")
    if w:
        out.append((f"Capacity being built ({dt.date.fromisoformat(w['date']):%b %Y} balance sheet)", [
            ("Capital work-in-progress", f"{'₹' if stock.get('currency', 'INR') == 'INR' else stock['currency'] + ' '}{engine.inr(w['now'] / 1e7)} cr ({w['rise']:+.0f}% in {w['months']} months)"),
            ("Share of fixed assets", f"{w['share']:.1f}%")]))

    meet = got["results"].get(sym)
    out.append(("What else to know", [
        ("Next results", f"{meet:%d %b %Y}" if meet else f"date not announced (due by {results_deadline(today):%d %b %Y})"),
        ("Earlier alerts", "; ".join(earlier) if earlier else "none")]))
    return out
