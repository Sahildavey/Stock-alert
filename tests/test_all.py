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
from screener import data, engine, extras, holdings, news, notify

CFG = json.loads((ROOT / "config/criteria.json").read_text())
CR = 1e7
LATE_OK = dict(q_sales_growth=15, q_profit_growth=20, cfo_pat_3y=80, pledge_pct=9.9)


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
        self.assertTrue(engine.check_fundamentals({**m, **LATE_OK}, CFG["fundamental"])[0])

    def test_indian_commas(self):
        self.assertEqual([engine.inr(x) for x in (5, 999, 1000, 172645, 12345678)], ["5", "999", "1,000", "1,72,645", "1,23,45,678"])
        self.assertEqual(engine.inr(-123456.789, 2), "-1,23,456.79")

    def test_boundaries(self):
        m = dict(market_cap_cr=10001, sales_growth_yoy=15.1, sales_cagr_3y=15.1, profit_growth_yoy=20.1,
                 profit_cagr_3y=20.1, peg=1.0, roe_min_3y=15.1, roce=15.1, **LATE_OK)
        ok = lambda **k: engine.check_fundamentals({**m, **k}, CFG["fundamental"])[0]
        self.assertTrue(ok())                              # PEG of exactly 1 passes
        self.assertFalse(ok(peg=1.01))
        self.assertFalse(ok(market_cap_cr=10000))          # "greater than" excludes equal
        self.assertFalse(ok(roce=15))
        self.assertFalse(ok(roce=None))                    # missing never passes
        for k, bad in dict(q_sales_growth=14.9, q_profit_growth=19.9, cfo_pat_3y=79.9, pledge_pct=10).items():
            self.assertFalse(ok(**{k: bad}), k)
        self.assertFalse(ok(cfo_pat_3y=None))
        self.assertTrue(ok(q_sales_growth=None, pledge_pct=None))      # these two warn instead
        self.assertEqual(engine.unchecked({**m, "pledge_pct": None}, CFG["fundamental"]), ["pledge_pct"])

    def test_late_figures(self):
        t, y = dt.date(2026, 12, 25), self.Y
        q = {"quarter": "2026-09-30", "sales_growth": -28.7, "profit_growth": None}
        cfo = {"2026-03-31": 200, "2025-03-31": 100, "2024-03-31": 60, "2023-03-31": 9999}
        got = extras.late_metrics({"quarter": q, "cfo": cfo}, y, t)
        self.assertEqual(got, {"q_sales_growth": -28.7, "q_profit_growth": None, "cfo_pat_3y": round(360 / 518.7 * 100, 2)})
        self.assertIsNone(extras.late_metrics({"quarter": {**q, "quarter": "2026-03-31"}, "cfo": {}}, y, t)["q_sales_growth"])
        self.assertIsNone(extras.late_metrics({"cfo": {"2026-03-31": 200}}, y, t)["cfo_pat_3y"])
        self.assertEqual(holdings.latest_pledge({"2026-09-30": {"pledge": 24.85}, "2026-06-30": {"pledge": 1}}, t), 24.85)
        self.assertIsNone(holdings.latest_pledge({"2026-09-30": {"fii": 1}, "2026-06-30": {"pledge": 1}}, t))

    def test_refresh_extended_order_and_blocking(self):
        T = mock.Mock(); T.return_value.get_cash_flow.side_effect = OSError("429")
        uni = {f"S{i}": {"ticker": f"S{i}.NS"} for i in range(9)}
        cache = {"S0": {"checked": "2026-12-24", "cfo": {}, "quarter": None, "cwip": []}, "S1": {"checked": "2026-12-20", "cfo": {"a": 1}, "quarter": None}}
        with mock.patch.object(extras.yf, "Ticker", T), mock.patch.object(extras.time, "sleep"):
            c = extras.refresh_extended(cache, [(s, 0) for s in uni], uni, dt.date(2026, 12, 25))
        self.assertEqual([x.args[0] for x in T.call_args_list], ["S1.NS", "S2.NS", "S3.NS", "S4.NS", "S5.NS"])
        self.assertEqual(c["S1"]["cfo"], {"a": 1})                     # older figures survive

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

    def test_volume_surge(self):
        t = {"type": "volume_surge", "recent": 5, "base": 90, "multiple": 2, "price": "up", "enabled": True}
        close = [100.0] * 120 + [100.0 + i for i in range(1, 11)]
        vol = [1000] * 120 + [3000] * 10
        # 5-day average: 1400, 1800, 2200 -> crosses twice the 90-day 1000 on the third heavy day, once.
        self.assertEqual(engine.trigger_hits(t, close, vol), [122])
        self.assertEqual(engine.trigger_hits(t, close, [1000] * 120 + [1900] * 10), [])
        falling = [100.0] * 120 + [100.0 - i for i in range(1, 11)]
        self.assertEqual(engine.trigger_hits(t, falling, vol), [])
        self.assertEqual(engine.trigger_hits({**t, "price": "any"}, falling, vol), [122])
        gaps = list(vol); gaps[60:65] = [None] * 5
        self.assertEqual(engine.trigger_hits(t, close, gaps), [122])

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
                 {"type": "volume_spike", "period": 20, "multiple": 2, "enabled": True},
                 {"type": "volume_surge", "recent": 2, "base": 30, "multiple": 1.3, "price": "any", "enabled": True}]
        stocks = run.assemble(uni, cache, {}, dates, closes, vols, dt.date(2026, 12, 25))
        r = random.Random(2)
        for s in stocks.values():
            s["news"] = [{"kind": r.choice(list(news.KINDS)), "date": f"2026-12-{i:02d}", "pct": r.choice([None, 9.9, 10, 40])} for i in range(1, 6)]
            s["cwip"] = r.choice([None, {"date": "2026-09-30", "rise": r.choice([49, 50, 90]), "share": r.choice([9, 10, 30])}])
            run.set_late(s, {k: r.choice([v, v, v, None, v * 1.5 - 5]) for k, v in LATE_OK.items()})
        for s in stocks.values():
            s["own"] = {w + "_chg": round(r.gauss(0, 2), 2) for w in engine.OWNERS} if r.random() > .1 else None
        for s in stocks.values():                          # the page only carries recent volume
            s["vol"] = [None] * (len(dates) - 270) + s["vol"][-270:]
        cfgs = []
        for mode in ("any", "all"):
            for tech in (CFG["technical"], CFG["technical"] + extra):
                c = json.loads(json.dumps(CFG)); c["settings"]["trigger_mode"] = mode; c["technical"] = tech
                c["ownership"].append({"who": "both", "min_change": 2, "enabled": mode == "any"})
                cfgs.append(c)
        py = [{k: [engine.check_fundamentals(s["metrics"], c["fundamental"])[0],
                   [[d, l] for d, l in engine.find_events(c, dates, s["close"], s["vol"])],
                   engine.ownership_hits(c, s["own"]), [list(x) for x in engine.news_hits(c, s["news"], s["cwip"])]]
               for k, s in stocks.items()} for c in cfgs]
        html = (ROOT / "dashboard/template.html").read_text()
        logic = re.search(r"/\* ---- rule logic.*?/\* ---- end rule logic ---- \*/", html, re.S).group(0)
        js = ("const {D,cfgs}=JSON.parse(require('fs').readFileSync(0));" + logic +
              "console.log(JSON.stringify(cfgs.map(c=>Object.fromEntries(Object.entries(D.stocks).map(([k,s])=>"
              "[k,[checkF(s.metrics,c.fundamental).ok,findEvents(c,s).map(e=>[e.date,e.labels]),ownHits(c,s.own),newsHits(c,s.news,s.cwip)]])))))")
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
        for name, f in dict(CACHE="cache.json", LOG="log.csv", STATE="state.json", HOLDINGS="hold.json", PROFILES="prof.json", UNIVERSE="uni.json", EXTENDED="ext.json", NEWS="news.json", SITE="site/index.html").items():
            p = mock.patch.object(run, name, self.tmp / f); p.start(); self.addCleanup(p.stop)
        self.own, self.news = {}, {}
        for target, fn in [(news, dict(refresh=lambda c, s, t: c.update(items=self.news) or "")), (extras, dict(gather=lambda *a: {"nifty": [], "results": {}}, refresh_extended=lambda *a: demo.extended(self.c))), (holdings, dict(refresh=lambda c, s, t, detail=(): c.update(stocks=self.own) or "")), (data, dict(fetch_universe=lambda f: self.u, refresh_statements=lambda u, c, t: c, refresh_profiles=lambda c, t, d: {k: {"industry": "Widgets", "sector": "Industrials", "about": "Makes widgets."} for k in t},
                                       fetch_prices=lambda u: (self.dates, self.cl, self.vo))),
                           (notify, dict(send=lambda *a: self.sent.append(a)))]:
            for k, v in fn.items():
                p = mock.patch.object(target, k, v); p.start(); self.addCleanup(p.stop)

    def test_alerts_once_and_catches_up(self):
        (self.tmp / "state.json").write_text(json.dumps({"last_session": self.dates[-11]}))
        run.main()
        self.assertEqual(len(self.sent), 1)                # ten missed sessions, one email
        self.assertTrue(self.sent[0][0].startswith("Stock alert: DEMO"))
        run.main()
        self.assertEqual(len(self.sent), 1)                # nothing repeated

    def test_all_fundamentals_and_any_single_trigger(self):
        """Each trigger is made to fire alone. It must alert, but never for a stock failing one rule."""
        n = 400
        drop = [300 - .5 * i for i in range(n - 1)]                     # RSI at 0, 50 DMA below 200 DMA
        cases = {"DMA": None, "RSI": (drop + [drop[-1] + 40], [1000] * n),
                 "Volume surge": (drop + [drop[-1] + 4], [1000] * (n - 1) + [40000])}
        for k in range(1, n):                                          # a rise that crosses exactly on the last day
            c = [300 - .3 * i for i in range(n - k)] + [300 - .3 * (n - k - 1) + 1.0 * i for i in range(1, k + 1)]
            if n - 1 in engine.trigger_hits(CFG["technical"][0], c, [1000] * n):
                cases["DMA"] = (c, [1000] * n); break
        good = dict(market_cap_cr=20000, sales_growth_yoy=20, sales_cagr_3y=20, profit_growth_yoy=25, profit_cagr_3y=25,
                    peg=.9, roe_min_3y=20, roce=20, roe=20, **LATE_OK)
        dates = [f"{i:04d}" for i in range(n)]
        for name, (close, vol) in cases.items():
            stock = lambda m: {"name": "x", "metrics": m, "flags": [], "close": close, "vol": vol}
            got = run.new_alerts(CFG, {"OK": stock(good)}, dates, None, set())
            self.assertEqual(len(got), 1, name)
            self.assertEqual(len(got[0]["labels"]), 1, name)            # this one trigger and no other
            self.assertIn(name, got[0]["labels"][0])
            for rule in CFG["fundamental"]:
                worse = 50 if rule["op"] in ("<=", "<") else 1
                for bad in (worse,) if rule.get("if_missing") == "warn" else (worse, None):
                    self.assertEqual(run.new_alerts(CFG, {"NO": stock({**good, rule["metric"]: bad})}, dates, None, set()), [])

    def test_fii_buying_alerts_once_a_quarter_and_only_after_the_filter(self):
        (self.tmp / "state.json").write_text(json.dumps({"last_session": self.dates[-1]}))
        run.main(); before = len(self.sent)
        m = {s: {**engine.compute_metrics(self.u[s], self.c[s]["years"]), **LATE_OK} for s in self.u}
        ok = [s for s in m if engine.check_fundamentals(m[s], CFG["fundamental"])[0]]
        no = [s for s in m if s not in ok]
        f = lambda a, b: {"2026-09-30": {"filed": "2026-10-15T10:00:00", "fii": a, "dii": 5.0},
                          "2026-06-30": {"filed": "2026-07-15T10:00:00", "fii": b, "dii": 5.0}}
        self.own = {ok[0]: f(12.01, 11), ok[1]: f(12, 11), no[0]: f(20, 11)}   # over, exactly 1, fails filter
        run.main()
        self.assertEqual(len(self.sent), before + 1)
        text = self.sent[-1][1]
        self.assertIn(f"({ok[0]})", text); self.assertIn("FII stake up 1.01 points to 12.01%", text)
        for part in ("Widgets | Industrials", "Makes widgets.", "Last traded price: ₹", "ROCE, latest year"):
            self.assertIn(part, text)
        self.assertNotIn(f"({ok[1]})", text); self.assertNotIn(f"({no[0]})", text)
        run.main()
        self.assertEqual(len(self.sent), before + 1)

    def test_news_alerts(self):
        (self.tmp / "state.json").write_text(json.dumps({"last_session": self.dates[-1]}))
        run.main(); before = len(self.sent)
        m = {s: {**engine.compute_metrics(self.u[s], self.c[s]["years"]), **LATE_OK} for s in self.u}
        ok = [s for s in m if engine.check_fundamentals(m[s], CFG["fundamental"])[0]]
        no = [s for s in m if s not in ok]
        day = lambda n: (dt.datetime.now(run.IST).date() - dt.timedelta(days=n)).isoformat()
        sales = lambda s: self.c[s]["years"][0]["sales"] / 1e7
        item = lambda kind, d, amount=None: [{"kind": kind, "date": day(d), "text": "Something", "urls": [], "read": True, "amount": amount, "quote": None}]
        self.news = {ok[0]: item("live", 1), ok[1]: item("live", 20), ok[2]: item("order", 1, sales(ok[2]) * .12),
                     ok[3]: item("order", 1, sales(ok[3]) * .05), ok[4]: item("order", 1), no[0]: item("live", 1)}
        run.main()
        self.assertEqual(len(self.sent), before + 1)
        text = self.sent[-1][1]
        got = [i for i, s in enumerate(ok[:5]) if f"({s})" in text]
        self.assertEqual(got, [0, 2, 4])                              # recent, large, unreadable; not old, small
        self.assertNotIn(f"({no[0]})", text)
        self.assertIn("12% of annual sales", text); self.assertIn("size could not be read", text)
        self.news[ok[0]][0]["text"] = "Reworded"
        run.main(); self.assertEqual(len(self.sent), before + 1)

    def test_nse_failure_does_not_stop_the_run_and_is_reported(self):
        with mock.patch.object(holdings, "refresh", side_effect=OSError("blocked")):
            run.main()
            st = json.loads((self.tmp / "state.json").read_text())
            self.assertIn("nse_failing_since", st)
            st["nse_failing_since"] = "2026-01-01"; (self.tmp / "state.json").write_text(json.dumps(st))
            n = len(self.sent); run.main(); run.main()
        self.assertEqual([x[0] for x in self.sent[n:]], ["Stock alerts: NSE data is not updating"])

    def test_failed_email_is_retried(self):
        (self.tmp / "state.json").write_text(json.dumps({"last_session": self.dates[-11]}))
        with mock.patch.object(notify, "send", side_effect=OSError("mail down")):
            with self.assertRaises(OSError): run.main()
        run.main()
        self.assertEqual(len(self.sent), 1)

    def test_refused_company_list_falls_back_to_the_saved_one(self):
        for q in self.u.values(): q["last_price"] = 1.0
        run.main()
        saved = json.loads((self.tmp / "uni.json").read_text())
        self.assertEqual(len(saved["companies"]), 80)
        with mock.patch.object(data, "fetch_universe", side_effect=OSError("HTTP Error 401")):
            run.main()
            self.assertIn("Yahoo refused the company list", (self.tmp / "site/index.html").read_text())
            saved["saved"] = "2026-01-01"; (self.tmp / "uni.json").write_text(json.dumps(saved))
            with self.assertRaises(OSError): run.main()                # too old to trust

    def test_saved_values_move_with_the_price(self):
        q = lambda p: {"last_price": p, "market_cap_cr": 1000, "pe": 20, "pb": None}
        u = {"A": q(100), "SPLIT": q(500)}
        run.update_values(u, {"A": [90, 110, None], "SPLIT": [100]})
        self.assertAlmostEqual(u["A"]["market_cap_cr"], 1100); self.assertAlmostEqual(u["A"]["pe"], 22)
        self.assertEqual(u["SPLIT"]["market_cap_cr"], 1000)

    def test_backup_run_only_when_needed(self):
        at = lambda h: dt.datetime(2026, 12, 28, h, 17, tzinfo=run.IST)
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
            self.assertTrue(run.already_done({"completed_at": at(18).isoformat()}, at(22)))
            self.assertFalse(run.already_done({"completed_at": at(9).isoformat()}, at(18)))    # a morning run does not count
            self.assertFalse(run.already_done({}, at(22)))
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
            self.assertFalse(run.already_done({"completed_at": at(18).isoformat()}, at(22)))

    def test_missing_prices_stop_the_run(self):
        self.cl = dict(list(self.cl.items())[:10])
        with self.assertRaises(RuntimeError): run.main()


class Shareholding(unittest.TestCase):
    @staticmethod
    def filing(**pct):
        name = {"fii": "InstitutionsForeign", "dii": "InstitutionsDomestic", "public": "PublicShareholding", "others": "NonInstitutions", "promoter": "ShareholdingOfPromoterAndPromoterGroup"}
        ctx = "".join(f'<x:context id="{k}"><x:scenario><d:explicitMember dimension="a">s:{name[k]}Member</d:explicitMember></x:scenario></x:context>' for k in pct)
        val = "".join(f'<s:ShareholdingAsAPercentageOfTotalNumberOfShares contextRef="{k}">{v}</s:ShareholdingAsAPercentageOfTotalNumberOfShares>' for k, v in pct.items())
        return f'<x:xbrl xmlns:x="u:x" xmlns:d="u:d" xmlns:s="u:s">{ctx}{val}</x:xbrl>'.encode()

    def test_parse(self):
        p = holdings.parse_filing
        self.assertEqual(p(self.filing(fii=.1896, dii=.2871, others=.2383, public=.715)), {"fii": 18.96, "dii": 28.71, "promoter": 0.0, "pledge": 0.0})
        self.assertEqual(p(self.filing(fii=18.96, dii=28.71, public=71.5))["fii"], 18.96)
        self.assertEqual(p(self.filing(dii=.1, public=.4))["fii"], 0.0)
        tag = '<s:EncumberedShareUnderPledgedAsPercentageOfTotalNumberOfShares contextRef="promoter">0.2485</s:EncumberedShareUnderPledgedAsPercentageOfTotalNumberOfShares></x:xbrl>'
        got = p(self.filing(promoter=.6285, public=.3715, fii=.1).replace(b"</x:xbrl>", tag.encode()))
        self.assertEqual((got["promoter"], got["pledge"]), (62.85, 24.85))
        self.assertIsNone(p(self.filing(fii=.5, dii=.3, public=.6)))       # does not add up
        self.assertIsNone(p(self.filing(fii=.5)))

    def test_only_consecutive_quarters_are_compared(self):
        f = lambda x: {"filed": "2026-10-15T00:00:00", "fii": x, "dii": 1.0}
        t = dt.date(2026, 12, 25)
        self.assertEqual(holdings.latest_change({"2026-09-30": f(5), "2026-06-30": f(3.5)}, t)["fii_chg"], 1.5)
        self.assertIsNone(holdings.latest_change({"2026-09-30": f(5), "2026-03-31": f(3)}, t))
        self.assertIsNone(holdings.latest_change({"2026-09-30": {"filed": "x", "url": "u"}, "2026-06-30": f(3), "2026-03-31": f(1)}, t))
        self.assertIsNone(holdings.latest_change({"2026-03-31": f(5), "2025-12-31": f(3)}, t))   # too old

    def test_refresh_uses_revised_filing_and_stops_when_refused(self):
        row = lambda s, d, b, u: {"symbol": s, "date": d, "broadcastDate": b, "xbrl": f"https://nsearchives.nseindia.in/{u}.xml"}
        rows = [row("A", "30-SEP-2026", "13-OCT-2026 18:39:57", "old"), row("A", "30-SEP-2026", "20-OCT-2026 09:00:00", "new"),
                row("A", "30-JUN-2026", "18-JUL-2026 11:21:01", "jun"), row("A", "12-AUG-2026", "13-AUG-2026 11:21:01", "mid"),
                row("Z", "30-SEP-2026", "13-OCT-2026 18:39:57", "z")]
        got = []
        def get(url):
            got.append(url)
            return json.dumps(rows).encode() if "api" in url else self.filing(fii=.2 if "new" in url else .1, dii=.1, public=.5)
        c = {}
        with mock.patch.object(holdings, "_get", get):
            self.assertEqual(holdings.refresh(c, ["A"], dt.date(2026, 12, 25)), "")
        self.assertEqual([u for u in got if "api" not in u], ["https://nsearchives.nseindia.in/new.xml", "https://nsearchives.nseindia.in/jun.xml"])
        self.assertEqual(holdings.latest_change(c["stocks"]["A"], dt.date(2026, 12, 25))["fii_chg"], 10.0)
        with mock.patch.object(holdings, "_get", side_effect=OSError("403")):
            self.assertIn("403", holdings.refresh(c, ["A"], dt.date(2026, 12, 26)))
        self.assertIn("fii", c["stocks"]["A"]["2026-09-30"])


class Extras(unittest.TestCase):
    def test_returns_and_dates(self):
        s = [("2025-12-24", 80.0), ("2026-06-23", 90.0), ("2026-06-25", 95.0), ("2026-11-24", 100.0), ("2026-12-24", 110.0)]
        self.assertAlmostEqual(extras.price_return(s, 1), 10.0)
        self.assertAlmostEqual(extras.price_return(s, 6), (110 / 90 - 1) * 100)
        self.assertAlmostEqual(extras.price_return(s, 12), 37.5)
        self.assertIsNone(extras.price_return(s[1:], 12))
        self.assertEqual(extras.months_back(dt.date(2026, 3, 31), 1), dt.date(2026, 2, 28))
        d = extras.results_deadline
        self.assertEqual(d(dt.date(2026, 12, 25)), dt.date(2027, 2, 14))
        self.assertEqual(d(dt.date(2027, 1, 5)), dt.date(2027, 2, 14))
        self.assertEqual(d(dt.date(2027, 2, 20)), dt.date(2027, 5, 30))

    def test_quarter_growth(self):
        cols = [pd.Timestamp(x) for x in ("2026-09-30", "2026-06-30", "2025-09-30")]
        nan = float("nan")
        q = extras.quarter_growth(pd.DataFrame([[872e7, 638e7, 1223e7], [193e7, 109e7, nan], [193e7, 109e7, 387e7]],
                                               ["TotalRevenue", "NetIncomeCommonStockholders", "NetIncome"], cols))
        self.assertAlmostEqual(q["sales_growth"], -28.7, places=1); self.assertAlmostEqual(q["profit_growth"], -50.1, places=1)
        self.assertIsNone(extras.quarter_growth(pd.DataFrame([[1.0]], ["TotalRevenue"], cols[:1]))["sales_growth"])

    def test_results_dates(self):
        rows = [{"symbol": "A", "purpose": "Financial Results", "date": "28-Jan-2027"}, {"symbol": "A", "purpose": "Financial Results/Dividend", "date": "20-Jan-2027"},
                {"symbol": "B", "purpose": "Fund Raising", "date": "20-Jan-2027"}, {"symbol": "C", "purpose": "Financial Results", "date": "01-Dec-2026"}]
        with mock.patch.object(holdings, "_get", return_value=json.dumps(rows).encode()):
            self.assertEqual(extras.results_dates(dt.date(2026, 12, 25)), {"A": dt.date(2027, 1, 20)})

    def test_facts_survive_missing_sources(self):
        uni, cache, dates, closes, vols = demo.make(3)
        s = run.assemble(uni, cache, {}, dates, closes, vols, dt.date(2026, 12, 25))["DEMO01"]
        with mock.patch.object(extras, "fetch_nifty", side_effect=OSError("x")), mock.patch.object(extras, "results_dates", side_effect=OSError("x")):
            got = extras.gather(dates[-1], dt.date(2026, 12, 25))
        f = dict(extras.facts(CFG, "DEMO01", s, {}, s["close"][-1], dates, got, [], dt.date(2026, 12, 25)))
        self.assertEqual(f["Latest quarter"], [("Results", "not available")])
        self.assertEqual(dict(f["What else to know"])["Next results"], "date not announced (due by 14 Feb 2027)")


class News(unittest.TestCase):
    def test_real_wording(self):
        x = "ABC Limited has informed the Exchange about "
        for want, desc, text in [
            ("live", "Commencement of commercial production/operations", x + "Commencement of Commercial Production by Waaree Solar Americas Inc."),
            ("live", "General Updates", x + "Commissioning of its Solar Power Facility."),
            (None, "Commencement of commercial production/operations", "The South Indian Bank Limited has informed the Exchange about Opening of New Branch"),
            ("delay", "Postponement of commercial production/operations", x + "Postponement of commercial production/operations"),
            ("order", "Bagging/Receiving of orders/contracts", x + "Bagging/Receiving of orders/contracts"),
            ("order", "Press Release", 'press release titled "Press release on receipt of Order aggregating to Rs. 523.21 Crore"'),
            (None, "Action(s) taken or orders passed", x + "orders passed."),
            (None, "General Updates", x + "receipt of GST demand order"),
            (None, "General Updates", x + "Clarification: misreporting in submission to US trade commission"),
            ("capex", "Capacity addition", x + "Capacity addition"),
            ("capex", "General Updates", x + "the approval of Capital Expenditure (CAPEX) by AE Components Private Limited"),
            (None, "Investor Presentation", x + "capacity expansion presentation"),
            (None, "Awarding of order(s)/contract(s)", x + "Awarding of order(s)/contract(s)"),
            (None, "Dividend", x + "Dividend")]:
            self.assertEqual(news.classify(desc, text), want, text)

    def test_amounts(self):
        f = news.find_amount
        self.assertEqual(f("Order book is Rs. 9,000 crore. Received an order aggregating to Rs. 523.21 Crore from GETCO.", "order")[0], 523.21)
        self.assertEqual(f("contract worth INR 1,250 million", "order")[0], 125.0)
        self.assertEqual(f("order valued at ₹ 45,00 lakhs", "order")[0], 45.0)
        self.assertEqual(f("The order is in the normal course.", "order"), (None, None))
        amount, quote = f("The line adds 300 MW of modules at Surat. It starts today.", "live")
        self.assertIsNone(amount); self.assertIn("300 MW", quote)

    def test_vague_titles_use_the_filing(self):
        text = "To BSE Limited Subject: Receipt of orders from GETCO for supply of Transformers aggregating to ₹ 296.54 crores Ref: Regulation 30 SEBI (Listing Obligations) Regulations, 2015"
        amount, quote = news.find_amount(text, "order")
        self.assertEqual(amount, 296.54); self.assertTrue(quote.endswith("aggregating to ₹ 296.54 crores"), quote)
        self.assertEqual(news.summary({"text": "Bagging/Receiving of orders/contracts", "quote": quote}), quote)
        self.assertEqual(news.summary({"text": "Order from GETCO", "quote": quote}), "Order from GETCO")

    def test_same_day_filings_are_merged(self):
        row = lambda d, t, u: {"symbol": "A", "desc": d, "attchmntText": t, "an_dt": "25-Nov-2026 19:30:45", "attchmntFile": f"https://nsearchives.nseindia.in/{u}.pdf"}
        items = {}
        news.add_rows(items, [row("Bagging/Receiving of orders/contracts", "A Limited has informed the Exchange about Bagging/Receiving of orders/contracts", "1"),
                              row("Press Release", 'A Limited has informed the Exchange regarding a press release dated November 25, 2026, titled "Press release on receipt of Order aggregating to Rs. 523.21 Crore".', "2")], {"A"})
        self.assertEqual(len(items["A"]), 1); self.assertEqual(len(items["A"][0]["urls"]), 2)
        self.assertEqual(news.read_details(items["A"]), 0)             # the title already has the amount
        self.assertEqual(news.attach(items["A"], 2000e7)[0]["pct"], 26.2)

    def test_work_in_progress(self):
        t = dt.date(2026, 12, 25)
        rows = [["2026-09-30", 885e7, 4536e7], ["2026-03-31", 621e7, 4172e7], ["2025-03-31", 302e7, 2980e7]]
        self.assertEqual(extras.cwip_change(rows, t)["months"], 6); self.assertEqual(extras.cwip_change(rows, t)["rise"], 42.5)
        self.assertEqual(extras.cwip_change(rows[:1] + [["2025-09-30", 400e7, 1e9]], t)["rise"], 121.2)
        self.assertIsNone(extras.cwip_change(rows[2:], t))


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

    def test_lost_price_is_asked_for_again(self):
        idx = pd.to_datetime(["2026-12-23", "2026-12-24"])
        full = lambda t, v: pd.DataFrame({("Close", t): [v, v], ("Volume", t): [1.0, 1.0]}, idx)
        first = full("A.NS", 5.0).join(full("B.NS", float("nan")))
        with mock.patch.object(data.yf, "download", side_effect=[first, full("B.NS", 7.0)]), mock.patch.object(data.time, "sleep"):
            _, c, _ = data.fetch_prices({"A": {"ticker": "A.NS"}, "B": {"ticker": "B.NS"}})
        self.assertEqual(c, {"A": [5.0, 5.0], "B": [7.0, 7.0]})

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

    def test_descriptions(self):
        self.assertEqual(data.shorten("Acme Co. Ltd. makes U.S. grade pumps. It exports. It was founded in 1990."),
                         "Acme Co. Ltd. makes U.S. grade pumps. It exports.")
        self.assertTrue(data.shorten("word " * 200).endswith("word..."))
        self.assertEqual(data.shorten(None), "")
        T = mock.Mock(); T.return_value.get_info.side_effect = [{"industry": "Pumps", "longBusinessSummary": "Makes pumps."}] + [OSError("x")] * 9
        with mock.patch.object(data.yf, "Ticker", T), mock.patch.object(data.time, "sleep"):
            c = data.refresh_profiles({"OLD": {"checked": "2026-12-01"}}, {k: k for k in ("OLD", "A", "B", "C", "D", "E")}, dt.date(2026, 12, 25))
        self.assertEqual(sorted(c), ["A", "OLD"]); self.assertEqual(T.call_count, 4)

    def test_email_is_well_formed(self):
        m = {k: None for k in engine.METRICS}
        a = {"symbol": "M&M", "name": "A <b>", "date": "2026-12-24", "labels": ["RSI(14) crossed above 60"],
             "close": 10.0, "metrics": m, "flags": [], "price": 1234.5, "price_at": "24 Dec", "day_change": -1.5,
             "rules": [("PEG ratio", "0.80", "at most 1.00")], "facts": [("Price", [("52-week high", "₹2,000")])]}
        b = {**a, "labels": ["DII stake up"], "filing": True, "date": "2026-10-15"}
        with mock.patch.object(notify.smtplib, "SMTP_SSL") as S, \
             mock.patch.dict(os.environ, {"EMAIL_USER": "a@b.c", "EMAIL_APP_PASSWORD": "x y"}):
            notify.send(*notify.alert_email([a, b], "https://x.y", "2026-12-24", 3, []))
            srv = S.return_value.__enter__.return_value
            srv.login.assert_called_with("a@b.c", "xy")
            msg = srv.send_message.call_args[0][0]
        self.assertIn("Stock alert: M&M (", msg["Subject"])          # two triggers, one block
        self.assertIn("A &lt;b&gt;", msg.get_body(("html",)).get_content())


if __name__ == "__main__":
    unittest.main()
