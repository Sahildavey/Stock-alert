"""python -m unittest discover tests   (Node.js is needed for the dashboard comparison)"""
import datetime as dt
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pandas as pd
import demo
import run
from screener import data, engine, notify

CFG = json.loads((ROOT / "config/criteria.json").read_text())
CR = 1e7


def year(fy, sales, profit, ebit=300, equity=1000, assets=2000, cl=500):
    return {"fy_end": fy, "sales": sales, "profit": profit, "ebit": ebit, "interest": 10, "equity": equity,
            "assets": assets, "cur_liab": cl, "cur_assets": 800, "debt": 100}


class Fundamentals(unittest.TestCase):
    Y = [year("2026-03-31", 1728, 219.7, 300, 1000), year("2025-03-31", 1440, 169, 250, 800),
         year("2024-03-31", 1200, 130, 200, 600), year("2023-03-31", 1000, 100, 150, 500)]

    def test_hand_worked_ratios(self):
        m = engine.compute_metrics({"market_cap_cr": 12000, "pe": 24}, self.Y)
        self.assertEqual(m["sales_growth_yoy"], 20.0)
        self.assertEqual(m["sales_cagr_3y"], 20.0)
        self.assertEqual(m["profit_growth_yoy"], 30.0)
        self.assertEqual(m["profit_cagr_3y"], 30.0)
        self.assertEqual(m["peg"], 0.8)                    # 24 / 30
        self.assertEqual(m["roe"], 24.41)                  # 219.7 / avg(1000, 800)
        self.assertEqual(m["roe_min_3y"], 23.64)           # 130 / avg(600, 500)
        self.assertEqual(m["roce"], 20.0)                  # 300 / (2000 - 500)
        self.assertTrue(engine.check_fundamentals(m, CFG["fundamental"])[0])

    def test_boundaries(self):
        m = dict(market_cap_cr=10001, sales_growth_yoy=15.1, sales_cagr_3y=15.1, profit_growth_yoy=20.1,
                 profit_cagr_3y=20.1, peg=1.0, roe_min_3y=15.1, roce=15.1)
        ok = lambda **k: engine.check_fundamentals({**m, **k}, CFG["fundamental"])[0]
        self.assertTrue(ok())                              # PEG of exactly 1 passes
        self.assertFalse(ok(peg=1.01))
        self.assertFalse(ok(market_cap_cr=10000))          # "greater than" excludes equal
        self.assertFalse(ok(roce=15))
        self.assertFalse(ok(roce=None))                    # missing never passes

    def test_falling_or_negative_profit_has_no_peg(self):
        fall = [year(f"{2026-i}-03-31", 100, p) for i, p in enumerate([50, 60, 70, 80])]
        self.assertIsNone(engine.compute_metrics({"pe": 10}, fall)["peg"])
        loss = [year(f"{2026-i}-03-31", 100, p) for i, p in enumerate([50, -5, 7, -80])]
        m = engine.compute_metrics({"pe": 10}, loss)
        self.assertIsNone(m["peg"]); self.assertIsNone(m["profit_growth_yoy"])


class Technicals(unittest.TestCase):
    def test_sma_cross_fires_once_on_the_right_day(self):
        close = [100 - i * .1 for i in range(250)] + [75 + i for i in range(60)]
        hits = engine.trigger_hits(CFG["technical"][0], close, [1] * 310)
        s = pd.Series(close)
        diff = s.rolling(50).mean() - s.rolling(200).mean()
        want = [i for i in range(200, 310) if diff[i] > 0 and diff[i - 1] <= 0]
        self.assertEqual(hits, want); self.assertEqual(len(hits), 1)

    def test_rsi_against_second_method(self):
        r = random.Random(3); x = [100.0]
        for _ in range(299): x.append(x[-1] * (1 + r.gauss(0, .02)))
        d = pd.Series(x).diff()
        def wilder(z):
            first = pd.Series([z[1:15].mean()] + list(z[15:]))
            return first.ewm(alpha=1 / 14, adjust=False).mean()
        g, l = wilder(d.clip(lower=0)), wilder((-d).clip(lower=0))
        for a, b in zip(engine.rsi(x, 14)[14:], 100 - 100 / (1 + g / l)):
            self.assertAlmostEqual(a, b, places=8)

    def test_flat_prices_never_trigger(self):
        for t in CFG["technical"]:
            self.assertEqual(engine.trigger_hits(t, [100.1] * 320, [1] * 320), [])

    def test_bad_rules_are_rejected(self):
        bad = json.loads(json.dumps(CFG)); bad["technical"][0]["fast"] = 250
        with self.assertRaises(ValueError): engine.validate(bad)


class DashboardMatchesPython(unittest.TestCase):
    def test_same_answers(self):
        uni, cache, dates, closes, vols = demo.make()
        closes["DEMO02"][50:53] = [None] * 3; vols["DEMO02"][50:53] = [None] * 3
        extra = [{"type": "price_sma_cross", "period": 100, "direction": "below", "enabled": True},
                 {"type": "high_breakout", "days": 60, "enabled": True},
                 {"type": "volume_spike", "period": 20, "multiple": 2, "enabled": True}]
        stocks = run.assemble(uni, cache, {}, dates, closes, vols, dt.date(2026, 12, 25))
        for s in stocks.values():                          # the page only carries recent volume
            s["vol"] = [None] * (len(dates) - 80) + s["vol"][-80:]
        cfgs = []
        for mode in ("any", "all"):
            for tech in (CFG["technical"], CFG["technical"] + extra):
                c = json.loads(json.dumps(CFG)); c["settings"]["trigger_mode"] = mode; c["technical"] = tech
                cfgs.append(c)
        py = [{k: [engine.check_fundamentals(s["metrics"], c["fundamental"])[0],
                   [[d, l] for d, l in engine.find_events(c, dates, s["close"], s["vol"])]]
               for k, s in stocks.items()} for c in cfgs]
        html = (ROOT / "dashboard/template.html").read_text()
        logic = re.search(r"/\* ---- rule logic.*?/\* ---- end rule logic ---- \*/", html, re.S).group(0)
        js = ("const {D,cfgs}=JSON.parse(require('fs').readFileSync(0));" + logic +
              "console.log(JSON.stringify(cfgs.map(c=>Object.fromEntries(Object.entries(D.stocks).map(([k,s])=>"
              "[k,[checkF(s.metrics,c.fundamental).ok,findEvents(c,s).map(e=>[e.date,e.labels])]])))))")
        res = subprocess.run(["node", "-e", js], input=json.dumps({"D": {"dates": dates, "stocks": stocks}, "cfgs": cfgs}),
                             capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(res.stdout), py)
        self.assertGreater(sum(len(v[1]) for v in py[0].values()), 100)


class FullRun(unittest.TestCase):
    """The whole daily job with Yahoo and the mail server replaced by stand-ins."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.sent = []
        self.u, self.c, self.dates, self.cl, self.vo = demo.make()
        (self.tmp / "cache.json").write_text(json.dumps(self.c))
        for name, f in dict(CACHE="cache.json", LOG="log.csv", STATE="state.json", SITE="site/index.html").items():
            p = mock.patch.object(run, name, self.tmp / f); p.start(); self.addCleanup(p.stop)
        for target, fn in [(data, dict(fetch_universe=lambda f: self.u, refresh_statements=lambda u, c, t: c,
                                       fetch_prices=lambda u: (self.dates, self.cl, self.vo))),
                           (notify, dict(send=lambda *a: self.sent.append(a)))]:
            for k, v in fn.items():
                p = mock.patch.object(target, k, v); p.start(); self.addCleanup(p.stop)

    def test_alerts_once_and_catches_up(self):
        (self.tmp / "state.json").write_text(json.dumps({"last_session": self.dates[-11]}))
        run.main()
        self.assertEqual(len(self.sent), 1)                # ten missed sessions, one email
        self.assertIn("triggered", self.sent[0][0])
        run.main()
        self.assertEqual(len(self.sent), 1)                # nothing repeated

    def test_failed_email_is_retried(self):
        (self.tmp / "state.json").write_text(json.dumps({"last_session": self.dates[-11]}))
        with mock.patch.object(notify, "send", side_effect=OSError("mail down")):
            with self.assertRaises(OSError): run.main()
        run.main()
        self.assertEqual(len(self.sent), 1)

    def test_missing_prices_stop_the_run(self):
        self.cl = dict(list(self.cl.items())[:10])
        with self.assertRaises(RuntimeError): run.main()


class YahooShapes(unittest.TestCase):
    def tables(self):
        cols = [pd.Timestamp(f"{y}-03-31") for y in (2026, 2025, 2024, 2023)]
        inc = pd.DataFrame([[4, 3, 2, 1], [4, 3, 2, 1], [2, 2, 1, 1]], ["TotalRevenue", "EBIT", "NetIncome"], cols, dtype=float)
        bal = pd.DataFrame([[9, 8, 7, 6], [19, 18, 17, 16]], ["StockholdersEquity", "TotalAssets"], cols, dtype=float)
        return inc, bal

    def test_statements_and_blocked_replies(self):
        inc, bal = self.tables()
        y = data._statement_years(inc, bal)
        self.assertEqual([x["fy_end"][:4] for x in y], ["2026", "2025", "2024", "2023"])
        self.assertEqual((y[0]["profit"], y[0]["cur_liab"]), (2.0, None))
        gap = inc.drop(columns=[pd.Timestamp("2025-03-31")])
        self.assertEqual(len(data._statement_years(gap, bal)), 1)
        uni = {f"S{i}": {"ticker": f"S{i}.NS", "market_cap_cr": 1} for i in range(30)}
        T = mock.Mock(); T.return_value.get_income_stmt.return_value = pd.DataFrame()
        T.return_value.get_balance_sheet.return_value = pd.DataFrame()
        old = {"S0": {"checked": "2026-01-01", "years": y}}
        with mock.patch.object(data.yf, "Ticker", T), mock.patch.object(data.time, "sleep"):
            c = data.refresh_statements(uni, old, dt.date(2026, 12, 25))
        self.assertEqual(c["S0"]["years"], y)              # good figures survive a block
        self.assertEqual(T.call_count, 15)                 # and it stops asking

    def test_universe_paging_and_duplicates(self):
        q = lambda s, c=5e11: {"symbol": s, "marketCap": c, "longName": s, "trailingPE": 20}
        pages = [{"quotes": [q("AAA.BO"), q("BBB.BO")], "total": 3}, {"quotes": [q("AAA.NS")], "total": 3}]
        with mock.patch.object(data.yf, "screen", side_effect=pages):
            u = data.fetch_universe(5000)
        self.assertEqual({k: v["ticker"] for k, v in u.items()}, {"AAA": "AAA.NS", "BBB": "BBB.BO"})
        self.assertEqual(u["AAA"]["market_cap_cr"], 50000)

    def test_prices(self):
        idx = pd.to_datetime(["2026-12-22", "2026-12-23", "2026-12-24"])
        cols = pd.MultiIndex.from_product([["Close", "Volume"], ["A.NS", "B.NS"]])
        df = pd.DataFrame([[1.234, 2, 10, 20], [None] * 4, [3, None, 30, None]], idx, cols, dtype=float)
        with mock.patch.object(data.yf, "download", return_value=df), mock.patch.object(data.time, "sleep"):
            d, c, v = data.fetch_prices({"A": {"ticker": "A.NS"}, "B": {"ticker": "B.NS"}})
        self.assertEqual(d, ["2026-12-22", "2026-12-24"])
        self.assertEqual(c, {"A": [1.23, 3.0], "B": [2.0, None]})

    def test_late_history_and_unfinished_day(self):
        cols = pd.MultiIndex.from_product([["Close", "Volume"], ["A.NS", "B.NS"]])
        def run_at(rows, idx, now):
            df = pd.DataFrame(rows, pd.to_datetime(idx), cols, dtype=float)
            t = pd.Timestamp("2026-12-24 15:30", tz="Asia/Kolkata").timestamp()
            u = {s: {"ticker": s + ".NS", "last_price": p, "last_volume": 7, "last_time": t} for s, p in (("A", 11), ("B", 22))}
            with mock.patch.object(data.yf, "download", return_value=df), mock.patch.object(data.time, "sleep"):
                return data.fetch_prices(u, pd.Timestamp(now, tz="Asia/Kolkata"))
        day23, blank = [10, 20, 5, 5], [None] * 4
        for rows, idx in (([day23], ["2026-12-23"]), ([day23, blank], ["2026-12-23", "2026-12-24"])):
            d, c, v = run_at(rows, idx, "2026-12-25 07:10")          # history is late: use the quote
            self.assertEqual((d, c["A"], v["B"]), (["2026-12-23", "2026-12-24"], [10.0, 11.0], [5, 7]))
        d, c, _ = run_at([day23, [10.5, 21, 1, 1]], ["2026-12-23", "2026-12-24"], "2026-12-24 12:00")
        self.assertEqual((d, c["A"]), (["2026-12-23"], [10.0]))       # market still open: ignore today
        d, c, _ = run_at([day23, [10.9, 21, 1, 1]], ["2026-12-23", "2026-12-24"], "2026-12-24 18:47")
        self.assertEqual(c["A"], [10.0, 10.9])                        # published history wins

    def test_email_is_well_formed(self):
        m = {k: None for k in engine.METRICS}
        a = {"symbol": "M&M", "name": "A <b>", "date": "2026-12-24", "labels": ["RSI(14) crossed above 60"],
             "close": 10.0, "metrics": m, "flags": []}
        with mock.patch.object(notify.smtplib, "SMTP_SSL") as S, \
             mock.patch.dict(os.environ, {"EMAIL_USER": "a@b.c", "EMAIL_APP_PASSWORD": "x y"}):
            notify.send(*notify.alert_email([a], "https://x.y", "2026-12-24", 3, []))
            srv = S.return_value.__enter__.return_value
            srv.login.assert_called_with("a@b.c", "xy")
            msg = srv.send_message.call_args[0][0]
        self.assertIn("1 stock triggered", msg["Subject"])
        self.assertIn("A &lt;b&gt;", msg.get_body(("html",)).get_content())


if __name__ == "__main__":
    unittest.main()
