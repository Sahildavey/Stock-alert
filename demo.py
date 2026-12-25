"""Builds a sample dashboard from invented companies: python demo.py"""
import datetime as dt
import json
import math
import random
from pathlib import Path

import run
from screener import engine, extras


def make(n=80, sessions=400, seed=11):
    rnd = random.Random(seed)
    day, dates = dt.date(2026, 12, 24), []
    while len(dates) < sessions:
        if day.weekday() < 5:
            dates.append(day.isoformat())
        day -= dt.timedelta(days=1)
    dates.reverse()
    uni, cache, closes, vols = {}, {}, {}, {}
    for i in range(n):
        s, strong = f"DEMO{i + 1:02d}", i % 3 == 0
        g = rnd.uniform(.19, .42) if strong else rnd.uniform(-.1, .3)
        sales, years = rnd.uniform(2000, 40000) * 1e7, []
        margin = rnd.uniform(.09, .2)
        for y in range(4):
            k = (1 + g) ** y * rnd.uniform(.97, 1.03)
            sl = sales / k
            pf = sl * margin * (1 - .012 * y if strong else rnd.uniform(.6, 1.2))
            eq = sl * (.38 if strong else rnd.uniform(.4, 1.3))
            bank = i % 11 == 5
            years.append({"fy_end": f"{2026 - y}-03-31", "sales": sl, "ebit": pf * 1.4, "profit": pf,
                          "interest": pf * .1, "equity": eq, "assets": eq * 1.9,
                          "cur_liab": None if bank else eq * .5, "cur_assets": None if bank else eq * .8,
                          "debt": eq * rnd.uniform(0, .9)})
        pe = rnd.uniform(14, 34) if strong else rnd.uniform(12, 70)
        uni[s] = {"ticker": s + ".NS", "exchange": "NSE", "name": f"Sample Company {i + 1:02d}", "pe": pe,
                  "market_cap_cr": years[0]["profit"] * pe / 1e7, "pb": rnd.uniform(1, 12),
                  "dividend_yield": rnd.uniform(0, 3), "fin_currency": "INR"}
        cache[s] = {"checked": "2026-12-24", "years": years}
        p, ph, c, v = rnd.uniform(80, 3000), rnd.uniform(0, 6.3), [], []
        for t in range(sessions):
            p *= 1 + .0035 * math.sin(t / 42 + ph) + .0004 + rnd.gauss(0, .013)
            c.append(round(p, 2)); v.append(int(rnd.lognormvariate(12, .5)))
        closes[s], vols[s] = c, v
    return uni, cache, dates, closes, vols


def extended(cache, seed=7):
    """Healthy cash flow and a good latest quarter for the invented companies."""
    rnd = random.Random(seed)
    return {s: {"checked": "2026-12-24", "cfo": {y["fy_end"]: y["profit"] * rnd.uniform(.9, 1.3) for y in c["years"]},
                "quarter": {"quarter": "2026-09-30", "sales": 3e9, "sales_ago": 2e9, "sales_growth": rnd.uniform(18, 45),
                            "profit": 3e8, "profit_ago": 2e8, "profit_growth": rnd.uniform(22, 60)}} for s, c in cache.items()}


if __name__ == "__main__":
    cfg = json.loads(Path("config/criteria.json").read_text())
    uni, cache, dates, closes, vols = make()
    stocks = run.assemble(uni, cache, {}, dates, closes, vols, dt.date(2026, 12, 25))
    rnd, ext = random.Random(5), extended(cache)
    for k, s in stocks.items():
        run.set_late(s, {**extras.late_metrics(ext[k], s["years"], dt.date(2026, 12, 25)), "pledge_pct": max(0, round(rnd.gauss(-2, 6), 2))})
        s["news"] = [{"kind": rnd.choice(["live", "order", "capex"]), "date": "2026-12-22", "text": "Sample announcement", "urls": [],
                      "amount": 900.0, "pct": 14.0, "quote": None}] if rnd.random() < .3 else []
        s["cwip"] = {"date": "2026-09-30", "now": 8e9, "then": 5e9, "months": 12, "rise": round(rnd.uniform(-20, 90), 1), "share": 18.0}
        f, d, a, b = rnd.uniform(3, 30), rnd.uniform(3, 30), round(rnd.gauss(0, 1.5), 2), round(rnd.gauss(0, 1.5), 2)
        s["own"] = {"quarter": "2026-09-30", "filed": "2026-10-15", "fii": round(f, 2), "dii": round(d, 2),
                    "both": round(f + d, 2), "fii_chg": a, "dii_chg": b, "both_chg": round(a + b, 2)}
    run.build_dashboard(cfg, stocks, dates, {"universe": len(uni), "notes": [], "holdings": len(uni), "extended": len(uni)}, Path("site/demo.html"), demo=True)
    ok = [s for s, x in stocks.items() if engine.check_fundamentals(x["metrics"], cfg["fundamental"])[0]]
    print(len(ok), "pass;", len(run.new_alerts(cfg, stocks, dates, dates[-6], set())), "alerts in 5 sessions")
