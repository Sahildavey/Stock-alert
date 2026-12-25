"""Pure rule logic: no network, no files. The dashboard repeats this logic in
JavaScript; tests/test_all.py checks that both give the same answers."""

METRICS = {
    "market_cap_cr": ("Market cap", "₹ cr"),
    "sales_growth_yoy": ("Sales growth, latest year", "%"),
    "sales_cagr_3y": ("Sales growth, 3-year CAGR", "%"),
    "sales_avg_3y": ("Sales growth, 3-year simple average", "%"),
    "profit_growth_yoy": ("Profit growth, latest year", "%"),
    "profit_cagr_3y": ("Profit growth, 3-year CAGR", "%"),
    "profit_avg_3y": ("Profit growth, 3-year simple average", "%"),
    "peg": ("PEG ratio", "x"),
    "pe": ("P/E ratio", "x"),
    "pb": ("Price to book", "x"),
    "roe": ("ROE, latest year", "%"),
    "roe_min_3y": ("ROE, lowest of last 3 years", "%"),
    "roce": ("ROCE, latest year", "%"),
    "roce_min_3y": ("ROCE, lowest of last 3 years", "%"),
    "net_margin": ("Net profit margin", "%"),
    "ebit_margin": ("EBIT margin", "%"),
    "debt_equity": ("Debt to equity", "x"),
    "interest_cover": ("Interest cover", "x"),
    "current_ratio": ("Current ratio", "x"),
    "dividend_yield": ("Dividend yield", "%"),
    "q_sales_growth": ("Sales growth, latest quarter on a year ago", "%"),
    "q_profit_growth": ("Profit growth, latest quarter on a year ago", "%"),
    "cfo_pat_3y": ("Operating cash flow to net profit, 3 years", "%"),
    "pledge_pct": ("Promoter shares pledged", "%"),
}
# Loaded after the others, most promising companies first.
LATE = ("q_sales_growth", "q_profit_growth", "cfo_pat_3y", "pledge_pct")
OPS = {
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
}
TRIGGERS = {  # type -> numeric fields with (min, max)
    "sma_cross": {"fast": (2, 300), "slow": (3, 300)},
    "rsi_cross": {"period": (2, 50), "level": (1, 99)},
    "price_sma_cross": {"period": (2, 300)},
    "high_breakout": {"days": (5, 300)},
    "volume_spike": {"period": (5, 50), "multiple": (1, 100)},
    "volume_surge": {"recent": (1, 20), "base": (20, 180), "multiple": (1, 100)},
}

def inr(v, decimals=0):
    """Indian digit grouping: 172645 -> 1,72,645"""
    whole, _, frac = f"{abs(v):.{decimals}f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    while head:
        head, tail = head[:-2], head[-2:] + "," + tail
    return ("-" if v < 0 else "") + tail + ("." + frac if frac else "")


NEWS = {"live": {}, "order": {"min_pct": (0, 1000)}, "capex": {}, "delay": {},
        "cwip": {"min_rise": (0, 10000), "min_share": (0, 100)}}
OWNERS = {"fii": "FII", "dii": "DII", "both": "FII + DII"}


def validate(cfg):
    """Raise ValueError with a readable message if the criteria file is wrong."""
    s = cfg["settings"]
    if s["trigger_mode"] not in ("any", "all"):
        raise ValueError("trigger_mode must be 'any' or 'all'")
    for k in ("universe_floor_cr", "all_window_sessions"):
        if not _num(s[k]) or s[k] <= 0:
            raise ValueError(f"{k} must be a positive number")
    for r in cfg["fundamental"]:
        if r["metric"] not in METRICS:
            raise ValueError(f"Unknown metric: {r['metric']}")
        if r["op"] not in OPS or not _num(r["value"]):
            raise ValueError(f"Bad condition for {r['metric']}")
        if r.get("if_missing", "fail") not in ("fail", "warn"):
            raise ValueError(f"{r['metric']}: if_missing must be 'fail' or 'warn'")
    for t in cfg["technical"]:
        if t["type"] not in TRIGGERS:
            raise ValueError(f"Unknown trigger: {t['type']}")
        for f, (lo, hi) in TRIGGERS[t["type"]].items():
            if not _num(t[f]) or not lo <= t[f] <= hi:
                raise ValueError(f"{t['type']}: {f} must be between {lo} and {hi}")
            if f not in ("level", "multiple") and t[f] != int(t[f]):
                raise ValueError(f"{t['type']}: {f} must be a whole number")
        if t["type"] == "sma_cross" and t["fast"] >= t["slow"]:
            raise ValueError("sma_cross: fast must be smaller than slow")
        if t["type"] == "volume_surge" and t.get("price", "up") not in ("up", "any"):
            raise ValueError("volume_surge: price must be 'up' or 'any'")
        if t.get("direction", "above") not in ("above", "below"):
            raise ValueError("direction must be 'above' or 'below'")
    for o in cfg.get("ownership", []):
        if o["who"] not in OWNERS or not _num(o["min_change"]) or not 0 <= o["min_change"] <= 100:
            raise ValueError("FII/DII rule: choose fii, dii or both, and a rise between 0 and 100 points")
    for n in cfg.get("news", []):
        if n["type"] not in NEWS:
            raise ValueError(f"Unknown news trigger: {n['type']}")
        for f, (lo, hi) in NEWS[n["type"]].items():
            if not _num(n[f]) or not lo <= n[f] <= hi:
                raise ValueError(f"{n['type']}: {f} must be between {lo} and {hi}")
    if not any(t["enabled"] for t in cfg["technical"]):
        raise ValueError("At least one technical trigger must be switched on")


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


# ---------- fundamentals ----------

def _growth(new, old):
    # Growth from a zero or negative base is not meaningful, so leave it blank.
    if new is None or old is None or old <= 0:
        return None
    return (new / old - 1) * 100


def _div(a, b, mult=1):
    return a / b * mult if a is not None and b is not None and b > 0 else None


def compute_metrics(quote, years):
    """quote: live figures. years: annual statements, newest first."""
    def col(name, i):
        return years[i].get(name) if i < len(years) else None

    def growths(name):
        return [_growth(col(name, i), col(name, i + 1)) for i in range(3)]

    def cagr(name):
        new, old = col(name, 0), col(name, 3)
        if new is None or old is None or old <= 0 or new <= 0:
            return None
        return ((new / old) ** (1 / 3) - 1) * 100

    def roe(i):
        close, opening = col("equity", i), col("equity", i + 1)
        if close is None:
            return None
        return _div(col("profit", i), (close + opening) / 2 if opening is not None else close, 100)

    def roce(i):
        a, l = col("assets", i), col("cur_liab", i)
        return None if a is None or l is None else _div(col("ebit", i), a - l, 100)

    def full(vals, fn):
        return None if any(v is None for v in vals) else fn(vals)

    avg = lambda v: sum(v) / len(v)
    pe = quote.get("pe")
    if pe is None and quote.get("fin_currency", "INR") == "INR":
        p = col("profit", 0)
        mc = quote.get("market_cap_cr")
        pe = _div(mc * 1e7 if mc else None, p)
    pcagr = cagr("profit")
    sales_g, profit_g = growths("sales"), growths("profit")
    interest = col("interest", 0)
    m = {
        "market_cap_cr": quote.get("market_cap_cr"),
        "sales_growth_yoy": sales_g[0], "sales_cagr_3y": cagr("sales"),
        "sales_avg_3y": full(sales_g, avg),
        "profit_growth_yoy": profit_g[0], "profit_cagr_3y": pcagr,
        "profit_avg_3y": full(profit_g, avg),
        # Shrinking profit would give a negative PEG that looks "cheap"; leave blank.
        "peg": _div(pe, pcagr),
        "pe": pe, "pb": quote.get("pb"),
        "roe": roe(0), "roe_min_3y": full([roe(i) for i in range(3)], min),
        "roce": roce(0), "roce_min_3y": full([roce(i) for i in range(3)], min),
        "net_margin": _div(col("profit", 0), col("sales", 0), 100),
        "ebit_margin": _div(col("ebit", 0), col("sales", 0), 100),
        "debt_equity": _div(col("debt", 0), col("equity", 0)),
        "interest_cover": _div(col("ebit", 0), abs(interest) if interest else None),
        "current_ratio": _div(col("cur_assets", 0), col("cur_liab", 0)),
        "dividend_yield": quote.get("dividend_yield"),
    }
    return {k: None if v is None else round(v, 2) for k, v in m.items()}


def check_fundamentals(metrics, rules):
    """Return (passes, failed metrics, missing metrics). A missing figure fails the
    stock, unless that rule says to warn instead (see unchecked)."""
    failed, missing = [], []
    for r in rules:
        if not r["enabled"]:
            continue
        v = metrics.get(r["metric"])
        if v is None:
            if r.get("if_missing") != "warn":
                missing.append(r["metric"])
        elif not OPS[r["op"]](v, r["value"]):
            failed.append(r["metric"])
    return not failed and not missing, failed, missing


def unchecked(metrics, rules):
    """Rules that could not be tested because the figure is missing."""
    return [r["metric"] for r in rules
            if r["enabled"] and r.get("if_missing") == "warn" and metrics.get(r["metric"]) is None]


def news_hits(cfg, news, cwip):
    """[(kind, date)] of the announcements and balance sheet changes that count.
    An order whose size could not be read is kept rather than missed."""
    out = []
    for n in cfg.get("news", []):
        if not n["enabled"]:
            continue
        if n["type"] == "cwip":
            if cwip and cwip["rise"] >= n["min_rise"] and cwip["share"] >= n["min_share"]:
                out.append(("cwip", cwip["date"]))
            continue
        for x in news or []:
            if x["kind"] == n["type"] and (x["kind"] != "order" or x.get("pct") is None or x["pct"] >= n["min_pct"]):
                out.append((x["kind"], x["date"]))
    return out


def ownership_hits(cfg, own):
    """Which FII/DII rules are met, in percentage points of the company's shares."""
    return [o["who"] for o in cfg.get("ownership", [])
            if own and o["enabled"] and own[o["who"] + "_chg"] > o["min_change"]]


# ---------- technicals ----------

def sma(x, n):
    out, total = [None] * len(x), 0.0
    for i, v in enumerate(x):
        total += v
        if i >= n:
            total -= x[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def rsi(x, n):
    """Wilder's RSI, the version used by Kite, TradingView and others."""
    out = [None] * len(x)
    if len(x) <= n:
        return out
    gain = loss = 0.0
    for i in range(1, len(x)):
        d = x[i] - x[i - 1]
        up, down = max(d, 0.0), max(-d, 0.0)
        if i <= n:
            gain += up / n
            loss += down / n
        else:
            gain = (gain * (n - 1) + up) / n
            loss = (loss * (n - 1) + down) / n
        if i >= n:
            out[i] = 50.0 if gain + loss == 0 else 100 * gain / (gain + loss)
    return out


EPS = 1e-7  # ignore floating-point noise when two lines are equal


def _crosses(a, b, above):
    hits = []
    for i in range(1, len(a)):
        if None in (a[i], b[i], a[i - 1], b[i - 1]):
            continue
        now, before = a[i] - b[i], a[i - 1] - b[i - 1]
        if (now > EPS and before <= EPS) if above else (now < -EPS and before >= -EPS):
            hits.append(i)
    return hits


def _volume_surge(t, close, vol):
    """Average volume of the last few sessions against the average of the sessions
    before them. Fires on the day the condition becomes true, not every day after."""
    r, b, need_up = int(t["recent"]), int(t["base"]), t.get("price", "up") == "up"
    hits, was = [], None
    for i in range(r + b - 1, len(close)):
        new, old = vol[i - r + 1:i + 1], [x for x in vol[i - r - b + 1:i - r + 1] if x is not None]
        if None in new or len(old) < 0.8 * b or sum(old) == 0:
            was = None
            continue
        now = sum(new) / r >= t["multiple"] * (sum(old) / len(old)) and (not need_up or close[i] > close[i - r])
        if now and was is False:
            hits.append(i)
        was = now
    return hits


def trigger_hits(t, close, vol):
    n, kind = len(close), t["type"]
    above = t.get("direction", "above") == "above"
    if kind == "sma_cross":
        return _crosses(sma(close, int(t["fast"])), sma(close, int(t["slow"])), above)
    if kind == "rsi_cross":
        return _crosses(rsi(close, int(t["period"])), [t["level"]] * n, above)
    if kind == "price_sma_cross":
        return _crosses(close, sma(close, int(t["period"])), above)
    if kind == "high_breakout":
        d = int(t["days"])
        return [i for i in range(d, n) if close[i] > max(close[i - d:i])]
    if kind == "volume_surge":
        return _volume_surge(t, close, vol)
    p = int(t["period"])  # volume_spike: today against the average of the previous p days
    hits = []
    for i in range(p, n):
        w = vol[i - p:i + 1]
        if None not in w and sum(w[:-1]) > 0 and w[-1] >= t["multiple"] * sum(w[:-1]) / p:
            hits.append(i)
    return hits


def trigger_label(t):
    d = t.get("direction", "above")
    return {
        "sma_cross": lambda: f"{t['fast']} DMA crossed {d} {t['slow']} DMA",
        "rsi_cross": lambda: f"RSI({t['period']}) crossed {d} {t['level']}",
        "price_sma_cross": lambda: f"Price crossed {d} {t['period']} DMA",
        "high_breakout": lambda: f"New {t['days']}-day closing high",
        "volume_surge": lambda: (f"Volume surge: {t['recent']}-day average at least {t['multiple']}x the previous "
                                 f"{t['base']}-day average" + (", price rising" if t.get("price", "up") == "up" else "")),
        "volume_spike": lambda: f"Volume {t['multiple']}x its {t['period']}-day average",
    }[t["type"]]()


def find_events(cfg, dates, close, vol):
    """Return [(date, [labels])], oldest first, for one stock."""
    keep = [i for i, c in enumerate(close) if c is not None]
    d = [dates[i] for i in keep]
    c = [close[i] for i in keep]
    v = [vol[i] for i in keep]
    active = [t for t in cfg["technical"] if t["enabled"]]
    hits = [(trigger_label(t), trigger_hits(t, c, v)) for t in active]
    by_day = {}
    for label, idx in hits:
        for i in idx:
            by_day.setdefault(i, []).append(label)
    if cfg["settings"]["trigger_mode"] == "all":
        w = cfg["settings"]["all_window_sessions"]
        by_day = {i: [f"{lab} ({d[max(j for j in idx if j <= i)]})" for lab, idx in hits]
                  for i in by_day if all(any(i - w < j <= i for j in idx) for _, idx in hits)}
    return [(d[i], by_day[i]) for i in sorted(by_day)]
