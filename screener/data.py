"""Everything that talks to Yahoo Finance, plus the local cache of statements."""
import csv
import datetime as dt
import json
import math
import re
import time
from pathlib import Path

import pandas as pd
import yfinance as yf
from yfinance import EquityQuery as Q
from yfinance.config import YfConfig

IST = "Asia/Kolkata"
SESSIONS = 400          # price history kept per stock
REFRESH_DAYS = 7        # re-read annual statements weekly
MAX_REFRESH = 1500      # cap per run; the rest carry over to the next run
PAUSE = 0.4             # seconds between statement requests

INCOME = {"sales": ["TotalRevenue"], "ebit": ["EBIT", "OperatingIncome"],
          "profit": ["NetIncomeCommonStockholders", "NetIncome"],
          "interest": ["InterestExpense"]}
BALANCE = {"equity": ["StockholdersEquity"], "assets": ["TotalAssets"],
           "cur_liab": ["CurrentLiabilities"], "cur_assets": ["CurrentAssets"],
           "debt": ["TotalDebt"]}


def _clean(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _retry(fn, tries=4):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            if i == tries - 1:
                raise
            wait = 20 * 2 ** i
            print(f"  {type(e).__name__}: {e}; retrying in {wait}s")
            time.sleep(wait)


def _page_all(query):
    rows, offset = [], 0
    while True:
        res = _retry(lambda: yf.screen(query, offset=offset, size=250,
                                       sortField="intradaymarketcap", sortAsc=False))
        quotes = res.get("quotes", [])
        rows += quotes
        offset += len(quotes)
        if not quotes or offset >= res.get("total", 0):
            return rows


def fetch_universe(floor_cr):
    """Every NSE/BSE company above the size floor, one line per company."""
    base = [Q("eq", ["region", "in"]), Q("is-in", ["exchange", "NSI", "BSE"]),
            Q("gt", ["intradaymarketcap", floor_cr * 1e7])]
    out = {}
    # NSE first, so a company listed on both exchanges keeps its NSE line.
    for q in sorted(_page_all(Q("and", base)), key=lambda r: r["symbol"].endswith(".BO")):
        base_sym, _, suffix = q["symbol"].rpartition(".")
        if suffix not in ("NS", "BO") or base_sym in out:
            continue
        cap = _clean(q.get("marketCap"))
        out[base_sym] = {
            "ticker": q["symbol"], "exchange": "NSE" if suffix == "NS" else "BSE",
            "name": q.get("longName") or q.get("shortName") or base_sym,
            "market_cap_cr": cap / 1e7 if cap else None,
            "pe": _clean(q.get("trailingPE")), "pb": _clean(q.get("priceToBook")),
            "dividend_yield": _clean(q.get("dividendYield")),
            "fin_currency": q.get("financialCurrency") or "INR",
            "last_price": _clean(q.get("regularMarketPrice")),
            "high52": _clean(q.get("fiftyTwoWeekHigh")), "low52": _clean(q.get("fiftyTwoWeekLow")),
            "last_volume": _clean(q.get("regularMarketVolume")),
            "last_time": _clean(q.get("regularMarketTime")),
        }
    return out


def _statement_years(income, balance):
    def pick(df, names, date):
        for n in names:
            if df is not None and n in df.index and date in df.columns:
                v = _clean(df.at[n, date])
                if v is not None:
                    return v
        return None

    dates = sorted(set(income.columns), reverse=True)
    years = []
    for d in dates:
        row = {"fy_end": pd.Timestamp(d).strftime("%Y-%m-%d")}
        row.update({k: pick(income, n, d) for k, n in INCOME.items()})
        row.update({k: pick(balance, n, d) for k, n in BALANCE.items()})
        if row["sales"] is not None or row["profit"] is not None:
            years.append(row)
    # Growth compares neighbours, so stop at the first gap or odd-length year.
    kept = years[:1]
    for y in years[1:]:
        gap = pd.Timestamp(kept[-1]["fy_end"]) - pd.Timestamp(y["fy_end"])
        if not 350 <= gap.days <= 380:
            break
        kept.append(y)
    return kept[:5]


def load_cache(path):
    p = Path(path)
    return json.loads(p.read_text()) if p.exists() else {}


def save_cache(path, cache):
    lines = [f"{json.dumps(k)}: {json.dumps(cache[k])}" for k in sorted(cache)]
    Path(path).write_text("{\n" + ",\n".join(lines) + "\n}\n")


def refresh_statements(universe, cache, today=None):
    """Re-read accounts that are a week old, with yfinance told not to hide errors."""
    was = YfConfig.debug.hide_exceptions
    YfConfig.debug.hide_exceptions = False
    try:
        return _refresh(universe, cache, today)
    finally:
        YfConfig.debug.hide_exceptions = was


def _refresh(universe, cache, today):
    today = today or dt.date.today()
    cutoff = (today - dt.timedelta(days=REFRESH_DAYS)).isoformat()
    due = sorted((s for s in universe if cache.get(s, {}).get("checked", "") <= cutoff),
                 key=lambda s: (cache.get(s, {}).get("checked", ""), -(universe[s]["market_cap_cr"] or 0)))
    print(f"Statements due for refresh: {len(due)}")
    streak = empty = 0
    retry_soon = (today - dt.timedelta(days=REFRESH_DAYS - 2)).isoformat()
    for sym in due[:MAX_REFRESH]:
        try:
            t = yf.Ticker(universe[sym]["ticker"])
            income = t.get_income_stmt(pretty=False, freq="yearly")
            time.sleep(PAUSE)
            balance = t.get_balance_sheet(pretty=False, freq="yearly")
            time.sleep(PAUSE)
            got_both = all(x is not None and not x.empty for x in (income, balance))
            years = _statement_years(income, balance) if got_both else []
            if years:
                cache[sym] = {"checked": today.isoformat(), "years": years}
                empty = 0
            else:
                # yfinance can return an empty table when Yahoo is blocking it, so
                # keep any older figures, try again in two days, and stop on a long run.
                cache[sym] = {"checked": retry_soon, "years": cache.get(sym, {}).get("years", [])}
                empty += 1
                if empty >= 15:
                    print("  15 empty replies in a row; stopping, the rest carry over.")
                    for s in due[due.index(sym) - 14:due.index(sym) + 1]:
                        cache[s]["checked"] = ""
                    break
            streak = 0
        except Exception as e:
            streak += 1
            print(f"  {sym}: {type(e).__name__}: {e}")
            if streak >= 5:
                print("  Too many failures in a row; carrying on with cached figures.")
                break
            time.sleep(10 * streak)
    return cache


def _finish_sessions(c, v, universe, now):
    """Fill closes Yahoo's history has not published yet, and drop an unfinished day.

    History can lag the exchange by hours, while the quote already holds the
    final price. Quotes are used only once that day's session is over.
    """
    def closed(day):
        return now >= day.tz_localize(IST) + pd.Timedelta(hours=16)

    c.index = v.index = pd.DatetimeIndex(c.index).tz_localize(None).normalize()
    prices, volumes = {}, {}
    for s in c.columns:
        q = universe[s]
        if not q.get("last_price") or not q.get("last_time"):
            continue
        day = pd.Timestamp(q["last_time"], unit="s", tz="UTC").tz_convert(IST).tz_localize(None).normalize()
        if closed(day) and day >= c.index[-1] and (day not in c.index or pd.isna(c.at[day, s])):
            prices.setdefault(day, {})[s] = q["last_price"]
            volumes.setdefault(day, {})[s] = q.get("last_volume")
    for day in prices:
        c, v = (x.reindex(x.index.union([day])) for x in (c, v))
        for s, p in prices[day].items():
            c.at[day, s] = p
            v.at[day, s] = float("nan") if volumes[day][s] is None else volumes[day][s]
        print(f"Filled {len(prices[day])} closes for {day:%Y-%m-%d} from live quotes")
    done = [closed(d) for d in c.index]
    return c[done], v[done]


def fetch_prices(universe, now=None):
    """Daily closes, adjusted for splits and bonuses but not dividends."""
    tickers = {v["ticker"]: s for s, v in universe.items()}
    names, closes, vols = list(tickers), {}, {}
    for i in range(0, len(names), 100):
        chunk = names[i:i + 100]
        df = _retry(lambda: yf.download(chunk, period="2y", interval="1d", auto_adjust=False,
                                        group_by="column", progress=False, threads=4, timeout=30))
        if df is None or df.empty:
            continue
        lost = [t for t in chunk if ("Close", t) not in df.columns or not df[("Close", t)].notna().any()]
        if lost and len(lost) < len(chunk):       # usually a passing glitch: ask once more, one by one
            again = yf.download(lost, period="2y", interval="1d", auto_adjust=False, group_by="column",
                                progress=False, threads=False, timeout=30)
            if again is not None and not again.empty:
                df = df.drop(columns=[c for c in df.columns if c[1] in lost]).join(again, how="outer")
        for t in chunk:
            if ("Close", t) in df.columns and df[("Close", t)].notna().any():
                closes[tickers[t]] = df[("Close", t)]
                vols[tickers[t]] = df[("Volume", t)]
        time.sleep(1)
    if not closes:
        return [], {}, {}
    c, v = pd.DataFrame(closes).sort_index(), pd.DataFrame(vols).sort_index()
    c, v = _finish_sessions(c, v, universe, now or pd.Timestamp.now(tz=IST))
    real = c.notna().mean(axis=1) >= 0.3      # drop days when the market was shut
    c, v = c[real].tail(SESSIONS), v[real].tail(SESSIONS)
    dates = [d.strftime("%Y-%m-%d") for d in c.index]
    return (dates,
            {s: [None if pd.isna(x) else round(float(x), 2) for x in c[s]] for s in c},
            {s: [None if pd.isna(x) else int(x) for x in v[s]] for s in v})


def load_overrides(path, metrics):
    """Hand corrections: symbol, metric, value, note."""
    out = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if not r.get("symbol"):
                continue
            if r["metric"] not in metrics:
                raise ValueError(f"overrides.csv: unknown metric {r['metric']}")
            out.setdefault(r["symbol"].strip().upper(), {})[r["metric"]] = float(r["value"])
    return out


def shorten(text, limit=320):
    """First sentence or two of a company description."""
    text = " ".join((text or "").split())
    if not text:
        return ""
    # A full stop ends a sentence unless it follows a common abbreviation or an initial.
    ends = [m.end(1) for m in re.finditer(r"([.!?])(?=\s+[A-Z]|$)", text)
            if not re.search(r"(\b(Ltd|Inc|Co|Corp|Pvt|No|St|Dr|Mr|Ms|M/s|vs)|\b[A-Z])\.$", text[:m.end(1)])]
    fits = [e for e in ends if e <= limit]
    if fits:
        return text[:fits[1] if len(fits) > 1 else fits[0]]
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(",;") + "..."


def refresh_profiles(cache, tickers, today):
    """Sector, industry and a short description, read once and renewed twice a year."""
    old = (today - dt.timedelta(days=180)).isoformat()
    failures = 0
    for sym, ticker in tickers.items():
        if cache.get(sym, {}).get("checked", "") > old:
            continue
        try:
            info = yf.Ticker(ticker).get_info() or {}
            time.sleep(PAUSE)
            if not (info.get("industry") or info.get("longBusinessSummary")):
                raise ValueError("no profile returned")
            cache[sym] = {"checked": today.isoformat(), "sector": info.get("sector") or "",
                          "industry": info.get("industry") or "", "about": shorten(info.get("longBusinessSummary"))}
            failures = 0
        except Exception as e:
            failures += 1
            print(f"  {sym} profile: {type(e).__name__}: {e}")
            if failures >= 3:
                break
    return cache
