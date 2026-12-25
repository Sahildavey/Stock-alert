"""Daily run: fetch, screen, build the dashboard, email new alerts."""
import csv
import datetime as dt
import json
import os
import sys
from pathlib import Path

from screener import data, engine, extras, holdings, news, notify

ROOT = Path(__file__).parent
CACHE = ROOT / "data/fundamentals.json"
UNIVERSE = ROOT / "data/universe.json"
NEWS = ROOT / "data/announcements.json"
EXTENDED = ROOT / "data/extended.json"
PROFILES = ROOT / "data/profiles.json"
HOLDINGS = ROOT / "data/shareholding.json"
LOG = ROOT / "data/alerts_log.csv"
STATE = ROOT / "data/state.json"
SITE = ROOT / "site/index.html"
VOLUME_SESSIONS = 270
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def flags_for(quote, years, closes, today):
    out = []
    if quote["fin_currency"] != "INR":
        out.append(f"accounts reported in {quote['fin_currency']}")
    if years and (today - dt.date.fromisoformat(years[0]["fy_end"])).days > 550:
        out.append(f"latest annual accounts are old ({years[0]['fy_end']})")
    c = [x for x in closes if x][-200:]
    if any(abs(b / a - 1) > 0.4 for a, b in zip(c, c[1:])):
        out.append("one-day price move above 40% in the last 200 sessions, possibly an unadjusted corporate action")
    return out


def assemble(universe, cache, overrides, dates, closes, vols, today):
    stocks = {}
    for sym, q in universe.items():
        if sym not in closes:
            continue
        years = cache.get(sym, {}).get("years", [])
        m = engine.compute_metrics(q, years)
        flags = flags_for(q, years, closes[sym], today)
        fixed = overrides.get(sym, {})
        m.update({k: None for k in engine.LATE})
        if fixed:
            m.update(fixed)
            flags.append("hand-corrected: " + ", ".join(fixed))
        stocks[sym] = {"name": q["name"], "exchange": q["exchange"], "metrics": m, "years": years,
                       "flags": flags, "fixed": sorted(fixed), "currency": q["fin_currency"], "close": closes[sym], "vol": vols[sym]}
    return stocks


def new_alerts(cfg, stocks, dates, last_seen, already):
    """Triggers since the previous run (or just the last session on a first run)."""
    out = []
    for sym, s in stocks.items():
        if not engine.check_fundamentals(s["metrics"], cfg["fundamental"])[0]:
            continue
        for date, labels in engine.find_events(cfg, dates, s["close"], s["vol"]):
            if date != dates[-1] and (not last_seen or date <= last_seen):
                continue
            labels = [x for x in labels if (sym, date, x) not in already]
            if labels:
                out.append({"symbol": sym, "name": s["name"], "date": date, "labels": labels,
                            "close": s["close"][dates.index(date)], "metrics": s["metrics"], "flags": s["flags"]})
    return sorted(out, key=lambda a: (a["date"], a["symbol"]), reverse=True)


def ownership_alerts(cfg, stocks, already):
    """Stocks that pass the filter and whose latest filing shows FII or DII buying.
    Sent once per stock and quarter."""
    out = []
    for sym, s in stocks.items():
        own = s.get("own")
        if not own or not engine.check_fundamentals(s["metrics"], cfg["fundamental"])[0]:
            continue
        quarter = dt.date.fromisoformat(own["quarter"]).strftime("%b %Y")
        labels = [f"{engine.OWNERS[w]} stake up {own[w + '_chg']:.2f} points to {own[w]:.2f}% ({quarter} quarter)"
                  for w in engine.ownership_hits(cfg, own)]
        labels = [x for x in labels if (sym, own["filed"], x) not in already]
        if labels:
            out.append({"symbol": sym, "name": s["name"], "date": own["filed"], "labels": labels, "filing": True,
                        "close": [c for c in s["close"] if c is not None][-1], "metrics": s["metrics"], "flags": s["flags"]})
    return out


def set_late(stock, values):
    """Fill the figures that load later, without touching hand corrections."""
    stock["metrics"].update({k: v for k, v in values.items() if k not in stock["fixed"]})


def ranking(cfg, stocks):
    """[(symbol, rules missed)], best first, judged on the figures every company has."""
    rules = [r for r in cfg["fundamental"] if r["metric"] not in engine.LATE]
    def key(sym):
        _, failed, missing = engine.check_fundamentals(stocks[sym]["metrics"], rules)
        return len(failed) + len(missing), -(stocks[sym]["metrics"]["market_cap_cr"] or 0)
    return [(s, key(s)[0]) for s in sorted(stocks, key=key)]


def add_extended(cfg, stocks, universe, today):
    cache = extras.refresh_extended(data.load_cache(EXTENDED), ranking(cfg, stocks), universe, today)
    data.save_cache(EXTENDED, cache)
    for sym, s in stocks.items():
        entry = cache.get(sym, {})
        s["quarter"] = entry.get("quarter")
        s["cwip"] = extras.cwip_change(entry.get("cwip"), today)
        set_late(s, extras.late_metrics(entry, s["years"], today))
    return sum(k in cache for k in stocks)


def add_holdings(cfg, stocks, today):
    """Attach the latest FII/DII figures. Never stops the run; returns an error text or ''."""
    cache = data.load_cache(HOLDINGS)
    try:
        error = holdings.refresh(cache, [s for s, _ in ranking(cfg, stocks)], today, detail=set(stocks))
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
    HOLDINGS.write_text(json.dumps(cache, indent=0, sort_keys=True) + "\n")
    for sym, s in stocks.items():
        filings = cache.get("stocks", {}).get(sym, {})
        s["own"] = holdings.latest_change(filings, today)
        set_late(s, {"pledge_pct": holdings.latest_pledge(filings, today)})
    if error:
        print(f"NSE shareholding problem: {error}")
    return error


def add_news(cfg, stocks, passed, today):
    """Attach company announcements. Opens PDFs only for stocks that pass the filter."""
    cache = data.load_cache(NEWS)
    try:
        error = news.refresh(cache, stocks, today)
        news.read_details([x for k in passed for x in cache["items"].get(k, [])])
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
    NEWS.write_text(json.dumps(cache, indent=0, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    for sym, s in stocks.items():
        sales = s["years"][0]["sales"] if s["years"] and s["currency"] == "INR" else None
        s["news"] = news.attach(cache.get("items", {}).get(sym, []), sales)
    if error:
        print(f"NSE announcements problem: {error}")
    return error


def news_label(x):
    size = ""
    if x["kind"] == "order":
        size = (f" of ₹{engine.inr(x['amount'])} cr, {x['pct']:.0f}% of annual sales" if x.get("pct") is not None
                else " (size could not be read, please check)")
    return f"{news.KINDS[x['kind']]}{size}: {news.summary(x)}"


def news_alerts(cfg, stocks, already, today):
    """Announcements of the last 7 days, and a jump in capital work-in-progress."""
    out, recent = [], (today - dt.timedelta(days=7)).isoformat()
    sent = {(sym, date, label.split(":")[0].split(" of ₹")[0].split(" (")[0]) for sym, date, label in already}
    for sym, s in stocks.items():
        if not engine.check_fundamentals(s["metrics"], cfg["fundamental"])[0]:
            continue
        for kind, date in engine.news_hits(cfg, s.get("news"), s.get("cwip")):
            if kind == "cwip":
                w = s["cwip"]
                label = (f"Capital work-in-progress: up {w['rise']:.0f}% in {w['months']} months to ₹{engine.inr(w['now'] / 1e7)} cr, "
                         f"{w['share']:.0f}% of fixed assets")
                when = f"balance sheet of {date}"
            else:
                label = news_label(next(x for x in s["news"] if (x["kind"], x["date"]) == (kind, date)))
                when = f"announced {date}"
                if date < recent:
                    continue
            # Compare the kind and date only, so a reworded filing is not sent twice.
            if (sym, date, label.split(":")[0].split(" of ₹")[0].split(" (")[0]) in sent:
                continue
            out.append({"symbol": sym, "name": s["name"], "date": date, "labels": [label], "when": when,
                        "close": [c for c in s["close"] if c is not None][-1], "metrics": s["metrics"], "flags": s["flags"]})
    return out


def add_details(cfg, alerts, stocks, universe, dates, today):
    """Everything the email shows for a company besides the trigger itself."""
    ops = {">": "above", ">=": "at least", "<": "below", "<=": "at most"}
    def show(metric, v):
        unit = engine.METRICS[metric][1]
        if v is None:
            return "not available"
        return f"₹{engine.inr(v)} cr" if unit == "₹ cr" else f"{v:,.2f}" if unit == "x" else f"{v:,.1f}%"
    if not alerts:
        return alerts
    last_session = dates[-1]
    got = extras.gather(last_session, today)
    fired = {(a["symbol"], a["date"], x) for a in alerts for x in a["labels"]}
    past = [r for r in log_rows() if (r["symbol"], r["date"], r["trigger"]) not in fired]
    for a in alerts:
        s, q = stocks[a["symbol"]], universe[a["symbol"]]
        closes = [c for c in s["close"] if c is not None]
        traded = dt.datetime.fromtimestamp(q["last_time"], IST) if q.get("last_time") else None
        if q.get("last_price") and traded and traded.date().isoformat() >= last_session:
            a["price"], a["price_at"] = q["last_price"], traded.strftime("%d %b %Y, %I:%M %p IST")
        else:
            a["price"], a["price_at"] = closes[-1], f"close of {last_session}"
        same_day = traded is None or traded.date().isoformat() <= last_session
        before = closes[-2] if same_day and len(closes) > 1 else closes[-1]
        a["day_change"] = (a["price"] / before - 1) * 100 if before else None
        a["profile"] = s.get("profile")
        a["news"] = [{"date": x["date"], "text": news_label(x), "quote": x.get("quote"), "url": (x["urls"] or [""])[0]}
                     for x in s.get("news", []) if x["date"] >= (today - dt.timedelta(days=60)).isoformat()][:6]
        earlier = [f"{r['trigger']} ({r['sent_at'][:10]})" for r in past if r["symbol"] == a["symbol"]][-3:]
        a["facts"] = extras.facts(cfg, a["symbol"], s, q, a["price"], dates, got, earlier, today)
        a["rules"] = [(engine.METRICS[r["metric"]][0], show(r["metric"], s["metrics"][r["metric"]]),
                       f"{ops[r['op']]} {show(r['metric'], r['value'])}") for r in cfg["fundamental"] if r["enabled"]]
    return alerts


def trigger_history(cfg, stocks, passed, sessions=200):
    """How often each trigger would have fired, to judge whether it is too noisy."""
    for t in cfg["technical"]:
        options = [{**t, "multiple": m} for m in (2, 3, 4, 5)] if t["type"] == "volume_surge" else [t]
        for o in options:
            n = 0
            for sym in passed:
                pairs = [(c, v) for c, v in zip(stocks[sym]["close"], stocks[sym]["vol"]) if c is not None]
                hits = engine.trigger_hits(o, [c for c, _ in pairs], [v for _, v in pairs])
                n += sum(i >= len(pairs) - sessions for i in hits)
            print(f"  history: {n} in {sessions} sessions: {engine.trigger_label(o)}")


def build_dashboard(cfg, stocks, dates, info, out=None, demo=False):
    out = out or SITE
    payload = {
        "demo": demo, "built": dt.datetime.now(IST).strftime("%d %b %Y, %H:%M IST"),
        "repo": os.environ.get("GITHUB_REPOSITORY", ""), "branch": os.environ.get("GITHUB_REF_NAME", "main"),
        "criteria": cfg, "dates": dates, "info": info, "metrics": engine.METRICS, "triggers": engine.TRIGGERS,
        # Enough volume for the longest volume rule over the longest period shown.
        "stocks": {k: {**s, "vol": s["vol"][-VOLUME_SESSIONS:]} for k, s in stocks.items()},
    }
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    html = (ROOT / "dashboard/template.html").read_text(encoding="utf-8").replace("/*DATA*/null", blob)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")


def log_rows():
    if not LOG.exists():
        return []
    with open(LOG, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def read_log():
    return {(r["symbol"], r["date"], r["trigger"]) for r in log_rows()}


def write_log(alerts):
    fresh = not LOG.exists()
    with open(LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if fresh:
            w.writerow(["sent_at", "symbol", "name", "date", "trigger", "close", "metrics"])
        now = dt.datetime.now(IST).isoformat(timespec="minutes")
        for a in alerts:
            for label in a["labels"]:
                w.writerow([now, a["symbol"], a["name"], a["date"], label, a["close"], json.dumps(a["metrics"])])


def dashboard_url():
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repo:
        return ""
    owner, name = repo.split("/")
    root = f"https://{owner.lower()}.github.io/"
    return root if name.lower() == f"{owner.lower()}.github.io" else f"{root}{name}/"


def get_universe(floor, today):
    """Today's company list, or the saved one (up to a week old) if Yahoo refuses."""
    try:
        universe = data.fetch_universe(floor)
        if len(universe) < 50:
            raise RuntimeError(f"Only {len(universe)} companies came back, so the data source has probably changed.")
    except Exception as e:
        saved = data.load_cache(UNIVERSE)
        if not saved or (today - dt.date.fromisoformat(saved["saved"])).days > 7:
            raise
        print(f"Using the company list saved on {saved['saved']} ({type(e).__name__}: {e})")
        return saved["companies"], saved["saved"]
    UNIVERSE.write_text(json.dumps({"saved": today.isoformat(), "companies": universe}, indent=0, sort_keys=True) + "\n")
    return universe, None


def update_values(universe, closes):
    """Move saved market cap, P/E and P/B in line with the latest closing price."""
    for sym, q in universe.items():
        c = [x for x in closes.get(sym, []) if x is not None]
        ratio = c[-1] / q["last_price"] if c and q.get("last_price") else 1
        if 0.5 < ratio < 1.6:       # outside this, more likely a split than a price move
            for k in ("market_cap_cr", "pe", "pb"):
                q[k] = q[k] * ratio if q[k] is not None else None


def already_done(state, now):
    """The second evening run is only a backup for the first."""
    done = state.get("completed_at")
    return bool(done and os.environ.get("GITHUB_EVENT_NAME") == "schedule"
                and dt.datetime.fromisoformat(done) >= now.replace(hour=16, minute=0, second=0, microsecond=0))


def main():
    now = dt.datetime.now(IST)
    today = now.date()
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if already_done(state, now):
        print("Today's evening check has already been completed.")
        return
    cfg = json.loads((ROOT / "config/criteria.json").read_text(encoding="utf-8"))
    engine.validate(cfg)
    overrides = data.load_overrides(ROOT / "data/overrides.csv", engine.METRICS)

    universe, saved_on = get_universe(cfg["settings"]["universe_floor_cr"], today)
    print(f"Universe: {len(universe)} companies")
    cache = data.refresh_statements(universe, data.load_cache(CACHE), today)
    data.save_cache(CACHE, cache)
    dates, closes, vols = data.fetch_prices(universe)
    if len(closes) < 0.8 * len(universe):
        raise RuntimeError(f"Prices arrived for only {len(closes)} of {len(universe)} companies.")

    if saved_on:
        update_values(universe, closes)
    stocks = assemble(universe, cache, overrides, dates, closes, vols, today)
    no_accounts = sum(not s["years"] for s in stocks.values())
    notes = []
    if saved_on:
        notes.append(f"Yahoo refused the company list today, so the list from {saved_on} was used with the latest prices.")
    if no_accounts:
        notes.append(f"{no_accounts} of {len(universe)} companies have no annual accounts available and could not be screened.")
    if (today - dt.date.fromisoformat(dates[-1])).days > 5:
        notes.append(f"Prices look stale: the last session is {dates[-1]}.")
    print("\n".join(notes))
    extended = add_extended(cfg, stocks, universe, today)
    nse_error = add_holdings(cfg, stocks, today)
    passed = [k for k, s in stocks.items() if engine.check_fundamentals(s["metrics"], cfg["fundamental"])[0]]
    news_error = add_news(cfg, stocks, passed, today)
    nse_error = "; ".join(x for x in (nse_error, news_error) if x)
    if nse_error:
        since = state.setdefault("nse_failing_since", today.isoformat())
        notes.append(f"NSE filings could not all be read (since {since}); FII/DII and company news alerts may be late.")
    else:
        state.pop("nse_failing_since", None)
        state.pop("nse_warned", None)
    for k in passed:
        gaps = engine.unchecked(stocks[k]["metrics"], cfg["fundamental"])
        if gaps:
            stocks[k]["flags"].append("could not be checked, no figure available: "
                                      + ", ".join(engine.METRICS[g][0].lower() for g in gaps))
    profiles = data.refresh_profiles(data.load_cache(PROFILES), {k: universe[k]["ticker"] for k in passed}, today)
    data.save_cache(PROFILES, profiles)
    for k in passed:
        stocks[k]["profile"] = profiles.get(k)
    trigger_history(cfg, stocks, passed)
    info = {"universe": len(universe), "no_prices": len(universe) - len(stocks), "notes": notes,
            "extended": extended, "holdings": sum(s["own"] is not None for s in stocks.values())}
    build_dashboard(cfg, stocks, dates, info)

    log = read_log()
    alerts = new_alerts(cfg, stocks, dates, state.get("last_session"), log) + ownership_alerts(cfg, stocks, log)
    alerts += news_alerts(cfg, stocks, log, today)
    add_details(cfg, alerts, stocks, universe, dates, today)
    passing = len(passed)
    for k in passed:
        print(f"  passes: {k} {json.dumps({r['metric']: stocks[k]['metrics'][r['metric']] for r in cfg['fundamental']})}")
    print(f"Session {dates[-1]}: {passing} pass the filter, {len(alerts)} new alerts")
    if alerts:
        notify.send(*alert_email_args(alerts, dates[-1], passing, notes))
        write_log(alerts)          # only after the email has gone, so a failure is retried
    elif "--sample-email" in sys.argv:
        sample = add_details(cfg, (news_alerts(cfg, stocks, set(), today) + ownership_alerts(cfg, stocks, set()))[:3], stocks, universe, dates, today)
        subject, text, html = alert_email_args(sample, dates[-1], passing, notes)
        notify.send("[Sample, not a new alert] " + subject, text, html)
        print(text)
    elif no_accounts > 0.25 * len(universe):
        notify.send("Stock alerts: check ran on incomplete data", " ".join(notes) +
                    " This is normal for the first few days while accounts load; if it continues, Yahoo is limiting access.")
    if nse_error and not state.get("nse_warned") and (today - dt.date.fromisoformat(state["nse_failing_since"])).days >= 5:
        notify.send("Stock alerts: NSE data is not updating", " ".join(notes) + f"\n\n{nse_error}")
        state["nse_warned"] = True
    state["last_session"], state["completed_at"] = dates[-1], now.isoformat(timespec="seconds")
    STATE.write_text(json.dumps(state) + "\n")


def alert_email_args(alerts, as_of, passing, notes):
    return notify.alert_email(alerts, dashboard_url(), as_of, passing, notes)


if __name__ == "__main__":
    if "--test-email" in sys.argv:
        notify.send("Stock alerts: test email", "Your alert email is set up correctly.")
        print("Test email sent.")
    else:
        try:
            main()
        except Exception as e:
            # Silence must never be mistaken for "no matches".
            try:
                notify.send("Stock alerts: today's check FAILED",
                            f"The daily check did not finish, so today's alerts may be missing.\n\n{type(e).__name__}: {e}")
            except Exception as e2:
                print(f"Could not send the failure email either: {e2}")
            raise
