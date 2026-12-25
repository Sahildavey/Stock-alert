"""FII and DII stakes from the quarterly shareholding filings on NSE.

Requests are spaced out and identify themselves. If NSE refuses, the run carries
on with the figures already saved.
"""
import calendar
import datetime as dt
import json
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

LIST_URL = "https://www.nseindia.com/api/corporate-share-holdings-master"
HEADERS = {"User-Agent": "stock-alerts/1.0 (personal screener)", "Accept": "*/*",
           "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-shareholding-pattern"}
PAUSE = 1.2
BUDGET = 12 * 60        # seconds of downloading per run; the rest carry over
FIRST_LOOKBACK = 200    # days, enough for the last two quarters
KEEP = 6                # quarters kept per company
TOTALS = {"InstitutionsForeignMember": "fii", "InstitutionsDomesticMember": "dii",
          "ShareholdingOfPromoterAndPromoterGroupMember": "promoter",
          "NonInstitutionsMember": "others", "PublicShareholdingMember": "public"}


def _get(url):
    host = urllib.parse.urlparse(url).hostname or ""
    if not url.startswith("https://") or not host.endswith((".nseindia.com", ".nseindia.in")):
        raise ValueError(f"Unexpected address: {url}")
    time.sleep(PAUSE)
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=40) as r:
        return r.read()


def _day(text):
    return dt.datetime.strptime(text.split()[0].title(), "%d-%b-%Y").date()


def previous_quarter(d):
    y, m = (d.year - 1, 12) if d.month <= 3 else (d.year, (d.month - 1) // 3 * 3)
    return dt.date(y, m, calendar.monthrange(y, m)[1])


def is_quarter_end(d):
    return d.month % 3 == 0 and d.day == calendar.monthrange(d.year, d.month)[1]


def parse_filing(raw):
    """Return the FII, DII, promoter and pledged percentages, or None if they do not add up."""
    root = ET.fromstring(raw)
    local = lambda t: t.rsplit("}", 1)[-1].rsplit(":", 1)[-1]
    contexts = {}
    for c in root:
        if local(c.tag) == "context":
            members = [local((e.text or "").strip()) for e in c.iter() if local(e.tag) in ("explicitMember", "typedMember")]
            contexts[c.get("id")] = members[0] if len(members) == 1 else None
    got, pledge = {}, 0.0
    for e in root:
        if (local(e.tag) == "EncumberedShareUnderPledgedAsPercentageOfTotalNumberOfShares"
                and TOTALS.get(contexts.get(e.get("contextRef"))) == "promoter" and (e.text or "").strip()):
            pledge = float(e.text)      # share of the promoters' own holding
        if local(e.tag) == "ShareholdingAsAPercentageOfTotalNumberOfShares":
            key = TOTALS.get(contexts.get(e.get("contextRef")))
            if key and (e.text or "").strip():
                got[key] = float(e.text)
    if "public" not in got:
        return None
    # Filings give fractions (0.2871); accept whole percentages too.
    scale = 1 if max(got.values()) > 1.0001 else 100
    got = {k: v * scale for k, v in got.items()}
    fii, dii = got.get("fii", 0.0), got.get("dii", 0.0)
    # Control total: institutions and the rest of the public cannot exceed the public total.
    if fii + dii + got.get("others", 0.0) > got["public"] + 0.1 or got["public"] > 100.1:
        return None
    return {"fii": round(fii, 2), "dii": round(dii, 2),
            "promoter": round(got.get("promoter", 0.0), 2), "pledge": round(pledge * scale, 2)}


def _read_index(cache, symbols, start, end):
    while start <= end:
        stop = min(start + dt.timedelta(days=30), end)
        q = urllib.parse.urlencode({"index": "equities", "from_date": f"{start:%d-%m-%Y}", "to_date": f"{stop:%d-%m-%Y}"})
        rows = json.loads(_get(f"{LIST_URL}?{q}"))
        rows = rows if isinstance(rows, list) else rows.get("data", [])
        print(f"  NSE filings {start} to {stop}: {len(rows)}")
        for r in rows:
            sym, url = r.get("symbol"), r.get("xbrl") or ""
            if sym not in symbols or not url.endswith(".xml"):
                continue
            try:
                quarter, filed = _day(r["date"]), dt.datetime.strptime(r["broadcastDate"].title(), "%d-%b-%Y %H:%M:%S")
            except (KeyError, ValueError, AttributeError):
                continue
            if not is_quarter_end(quarter):       # one-off filings after a share issue
                continue
            mine = cache["stocks"].setdefault(sym, {})
            old = mine.get(quarter.isoformat())
            if not old or filed.isoformat() > old["filed"]:        # a revised filing replaces the first
                mine[quarter.isoformat()] = {"filed": filed.isoformat(), "url": url}
        start = stop + dt.timedelta(days=1)


def refresh(cache, symbols, today, budget=BUDGET, detail=()):
    """symbols: most important first. detail: those that also need promoter figures.
    Updates the cache and returns an error text or ''."""
    cache.setdefault("stocks", {})
    known, failures, began = set(symbols), 0, time.monotonic()
    last = cache.get("listed_to")
    start = dt.date.fromisoformat(last) - dt.timedelta(days=5) if last else today - dt.timedelta(days=FIRST_LOOKBACK)
    # A company new to the list needs its older filings as well.
    if last and sum(s not in cache.get("seen", []) for s in symbols) > 0:
        start = today - dt.timedelta(days=FIRST_LOOKBACK)
    try:
        _read_index(cache, known, start, today)
        cache["listed_to"], cache["seen"] = today.isoformat(), sorted(known)
    except Exception as e:
        return f"{type(e).__name__}: {e}"
    error, done = "", 0
    for sym in symbols:
        mine = cache["stocks"].get(sym, {})
        for quarter in sorted(mine, reverse=True)[:2]:
            f = mine[quarter]
            if f.get("bad") or ("fii" in f and ("promoter" in f or sym not in detail)):
                continue
            if time.monotonic() - began > budget:
                print(f"  Read {done} filings; the rest carry over to the next run")
                return error
            try:
                raw = _get(f["url"])
                failures = 0
            except Exception as e:
                failures, error = failures + 1, f"{type(e).__name__}: {e}"
                print(f"  {sym} {quarter}: {error}")
                if failures >= 3:
                    return error
                continue
            try:
                found = parse_filing(raw)
            except (ET.ParseError, ValueError):
                found = None
            done += 1
            if found:
                f.update(found)
            else:
                f["bad"] = True
                print(f"  {sym} {quarter}: filing could not be read reliably")
        for quarter in sorted(mine, reverse=True)[KEEP:]:
            del mine[quarter]
    print(f"  Read {done} filings")
    return error


def latest_pledge(filings, today):
    """Pledged share of the promoters' holding in the newest filing, or None."""
    newest = max(filings, default=None)
    if not newest or (today - dt.date.fromisoformat(newest)).days > 200:
        return None
    return filings[newest].get("pledge")


def latest_change(filings, today):
    """Compare the newest quarter with the one before it. None if either is missing."""
    usable = {q: f for q, f in filings.items() if "fii" in f}
    if not filings or not usable:
        return None
    newest = max(filings)
    before = previous_quarter(dt.date.fromisoformat(newest)).isoformat()
    if newest not in usable or before not in usable or (today - dt.date.fromisoformat(newest)).days > 200:
        return None
    a, b = usable[newest], usable[before]
    out = {"quarter": newest, "filed": a["filed"][:10], "fii": a["fii"], "dii": a["dii"],
           "both": round(a["fii"] + a["dii"], 2)}
    out["fii_chg"], out["dii_chg"] = round(a["fii"] - b["fii"], 2), round(a["dii"] - b["dii"], 2)
    if "promoter" in a:
        out["promoter"], out["pledge"] = a["promoter"], a["pledge"]
        out["promoter_chg"] = round(a["promoter"] - b["promoter"], 2) if "promoter" in b else None
    out["both_chg"] = round(out["fii_chg"] + out["dii_chg"], 2)
    return out
