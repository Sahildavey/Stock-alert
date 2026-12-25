"""Company announcements on NSE: plants going live, orders, capex plans, delays."""
import datetime as dt
import io
import json
import re
import urllib.parse

from . import holdings

LIST_URL = "https://www.nseindia.com/api/corporate-announcements"
FIRST_LOOKBACK = 60     # days read on the first run
KEEP_DAYS = 90
MAX_READS = 60          # PDFs opened per run

KINDS = {"live": "New plant or project goes live", "order": "Order won",
         "capex": "New capacity or capex plan", "delay": "Project delayed"}
SKIP = re.compile(r"awarding of order|presentation|newspaper|analyst|credit rating|trading window|esop|clarification|spurt in volume|monitoring agency|shareholders meeting", re.I)
DELAY = re.compile(r"(?:postpone|delay|defer)\w*.{0,60}(?:commission|production|operation|project|plant|capex|expansion)|(?:commission|production|project|plant)\w*.{0,40}(?:postpone|delay|defer)", re.I)
LIVE = re.compile(r"commenc\w* (?:of )?(?:the )?(?:commercial |trial )?(?:production|operations?\b)|commission(?:ed|ing)\b|commercial (?:production|operation)|commences (?:commercial )?production", re.I)
NOT_LIVE = re.compile(r"branch|certificate of (?:registration|incorporation)|securities and exchange commission|trade commission|commission(?:ed|ing)? (?:a )?(?:report|study|survey)", re.I)
ORDER = re.compile(r"(?:receipt|receiv\w+|bag\w*|award\w*|secur\w+|w[io]n\w*) .{0,60}\b(?:orders?|contracts?)\b|letter of (?:award|intent|acceptance)|new orders? (?:worth|of)", re.I)
NOT_ORDER = re.compile(r"\b(?:gst|tax|penalty|demand|court|tribunal|nclt|adjudicat\w*|show cause|regulator\w*|customs|appellate|assessment)\b", re.I)
CAPEX = re.compile(r"\bcapex\b|capital expenditure|capacity (?:expansion|addition|enhancement)|(?:expansion|enhancement|addition) of .{0,40}capacity|new (?:manufacturing )?(?:plant|facility|factory)\b|greenfield|brownfield", re.I)

UNIT = {"crore": 1, "crores": 1, "cr": 1, "crs": 1, "lakh": .01, "lakhs": .01, "lacs": .01, "million": .1, "mn": .1, "billion": 100, "bn": 100}
MONEY = re.compile(r"(?:₹|\bRs\.?|\bINR|\bRupees)\s*\.?\s*([\d,]+(?:\.\d+)?)\s*/?-?\s*(crores?|crs?|lakhs?|lacs|million|mn|billion|bn)\b", re.I)
CAPACITY = re.compile(r"\b[\d,]+(?:\.\d+)?\s*(?:MWh?|GWh?|MWp|MTPA|TPA|TPD|MT|KL|KLPD|lakh units|million units|units per)\b")
NEAR_ORDER = re.compile(r"order|contract|worth|aggregat|consideration|award", re.I)
NOT_THIS = re.compile(r"order ?book|turnover|revenue|net worth|paid[- ]up|authori[sz]ed|market cap", re.I)


GENERIC = re.compile(r"^(?:bagging/receiving of orders?/contracts?|commencement of commercial production/operations?|capacity (?:addition|expansion)|postponement of commercial production/operations?|general updates|press release on receipt of order|receiving of order|awarding of order\(s\)/contract\(s\)|see the announcement)\W*$", re.I)


def summary(x):
    """The announcement's own words, or the filing's when the title says nothing."""
    return x["quote"] if GENERIC.match(x["text"]) and x.get("quote") else x["text"]


def classify(desc, text):
    """Which kind of news this is, or None. NSE's own category counts first."""
    desc, both = desc or "", f"{desc} {text}"
    low = desc.lower()
    if SKIP.search(desc):
        return None
    if low.startswith("postponement of commercial") or DELAY.search(text):
        return "delay"
    if (low.startswith("commencement of commercial") or LIVE.search(text)) and not NOT_LIVE.search(text):
        return "live"
    if (low.startswith("bagging") or ORDER.search(text)) and not (low.startswith("action") or NOT_ORDER.search(text)):
        return "order"
    if low.startswith("capacity addition") or CAPEX.search(both):
        return "capex"
    return None


def tidy(text):
    """Drop the standard opening and keep what was said."""
    t = " ".join(re.sub(r"&#8377;", "₹", text or "").split())
    t = re.sub(r"^.{0,120}?\b(?:informed|intimated) (?:to )?the (?:Stock )?Exchanges?s? ?(?:about|regarding|that|on)?\s*", "", t, flags=re.I)
    t = re.sub(r"^(?:a )?press release (?:dated [^,]+, ?\d{4}, )?titled\s*", "", t, flags=re.I).strip(" '\".")
    return (t[:1].upper() + t[1:] if len(t) <= 180 else t[:1].upper() + t[1:180].rsplit(" ", 1)[0] + "...") or "See the announcement"


def add_rows(items, rows, symbols):
    for r in rows:
        sym, text = r.get("symbol"), r.get("attchmntText") or ""
        if sym not in symbols:
            continue
        kind = classify(r.get("desc"), text)
        if not kind:
            continue
        try:
            when = dt.datetime.strptime(r["an_dt"].title(), "%d-%b-%Y %H:%M:%S").date().isoformat()
        except (KeyError, ValueError, AttributeError):
            continue
        url = r.get("attchmntFile") or ""
        url = url if url.lower().endswith(".pdf") else ""
        mine = items.setdefault(sym, [])
        same = next((x for x in mine if x["kind"] == kind and x["date"] == when), None)
        said = tidy(text)
        if same is None:            # one entry per kind and day: a press release often repeats the filing
            mine.append({"kind": kind, "date": when, "text": said, "urls": [url] if url else []})
        elif url not in same["urls"]:
            same["urls"] += [url] if url else []
            if len(said) > len(same["text"]):
                same["text"] = said
            same.pop("read", None)


def refresh(cache, symbols, today):
    """Read the announcement list day by day. Returns an error text or ''."""
    items = cache.setdefault("items", {})
    last = cache.get("listed_to")
    day = dt.date.fromisoformat(last) if last else today - dt.timedelta(days=FIRST_LOOKBACK)
    symbols, error, count = set(symbols), "", 0
    while day <= today:             # one day at a time, because long lists are cut short
        q = urllib.parse.urlencode({"index": "equities", "from_date": f"{day:%d-%m-%Y}", "to_date": f"{day:%d-%m-%Y}"})
        try:
            rows = json.loads(holdings._get(f"{LIST_URL}?{q}"))
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            break
        rows = rows if isinstance(rows, list) else rows.get("data", [])
        count += len(rows)
        add_rows(items, rows, symbols)
        cache["listed_to"] = day.isoformat()
        day += dt.timedelta(days=1)
    for v in items.values():        # contracts given out to others, kept by an earlier version
        v[:] = [x for x in v if not x["text"].lower().startswith("awarding of order")]
    old = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
    for sym in list(items):
        items[sym] = sorted((x for x in items[sym] if x["date"] >= old), key=lambda x: x["date"], reverse=True)
        if not items[sym]:
            del items[sym]
    print(f"Announcements read: {count}; relevant ones kept: {sum(map(len, items.values()))}")
    return error


def _sentence(text, start, end):
    """The words around a match, so the reader can judge it."""
    a = max(text.rfind(". ", 0, start) + 2 if ". " in text[:start] else 0, start - 130)
    b = text.find(". ", end)
    b = min(b + 1 if b >= 0 else len(text), end + 90)
    if a and text[a - 1:a] != " ":
        a = text.find(" ", a) + 1
    cut = re.search(r"\s*(?:Ref(?:erence)?\s*:|(?:Intimation )?under Regulation 30|Regulation 30\b|Dear Sir|Sub(?:ject)?\s*:)", text[end:b])
    if cut:
        return ("..." if a else "") + text[a:end + cut.start()].strip(" -,;")
    return ("..." if a and text[a - 2:a] != ". " else "") + text[a:b].strip() + ("..." if b < len(text) and text[b - 1] != "." else "")


def find_amount(text, kind):
    """(₹ crore, quoted words), or (None, words about capacity), or (None, None)."""
    text = " ".join(text.split())
    for m in MONEY.finditer(text):
        around = text[max(0, m.start() - 110):m.end() + 60]
        if kind == "order" and (not NEAR_ORDER.search(around) or NOT_THIS.search(text[max(0, m.start() - 60):m.end() + 25])):
            continue
        if kind != "order" and NOT_THIS.search(text[max(0, m.start() - 60):m.end() + 25]):
            continue
        amount = float(m.group(1).replace(",", "") or 0) * UNIT[m.group(2).lower()]
        if amount >= .5:
            return round(amount, 2), _sentence(text, m.start(), m.end())
    m = CAPACITY.search(text)
    return (None, _sentence(text, m.start(), m.end())) if m and kind != "order" else (None, None)


def pdf_text(raw, pages=6):
    from pypdf import PdfReader
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(raw)).pages[:pages])


def read_details(items):
    """Open the PDFs of these announcements and look for an amount or a capacity."""
    reads = 0
    for x in items:
        if x.get("read"):
            continue
        x["amount"], x["quote"] = find_amount(x["text"], x["kind"])
        failed = False
        for url in x["urls"][:3]:
            if x["amount"] is not None or reads >= MAX_READS:
                break
            reads += 1
            try:
                amount, quote = find_amount(pdf_text(holdings._get(url)), x["kind"])
            except Exception as e:
                print(f"  announcement not readable: {type(e).__name__}: {str(e)[:80]}")
                failed = isinstance(e, OSError)
                continue
            if amount is not None or not x["quote"]:
                x["amount"], x["quote"] = amount, quote or x["quote"]
        x["read"] = not failed and reads < MAX_READS
    return reads


def attach(items, sales):
    """Add each order's size against annual sales (both in rupees)."""
    return [{**x, "pct": round(x["amount"] / (sales / 1e7) * 100, 1) if x.get("amount") and sales else None} for x in items]
