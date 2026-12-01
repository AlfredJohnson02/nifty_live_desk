"""Nifty options assistant.

  python main.py snapshot data/kite_snapshot_2026-11-23.csv --prev-close 25800.6 --expiry-today
  python main.py sim --seed 7                 # one imaginary trading day, alerts printed
  python main.py sim --days 20                # 20 imaginary days, summary only (sanity test of the rules)
  python main.py sim --seed 7 --flow-log      # also saves data/footprint_SIM_<date>.csv for the dashboard
  python main.py sim --seed 7 --claude        # same, with Claude (your Pro account via Claude Code) as analyst
  python main.py upstox-login                 # each morning: opens the Upstox login, saves the day's token
  python main.py live --broker upstox --claude   # real Upstox data (free API) + Claude analyst
  python main.py login <request_token>        # Zerodha alternative (Kite Connect, Rs 500/month)
  python main.py live --broker kite
"""
import argparse
import os
import sys
from datetime import date, timedelta

from alerts import Alerter
from config import Config
import feeds
import strategy as S


def make_analyst(cfg, use_claude):
    if not (use_claude or cfg.analyst.enabled):
        return None
    from claude_analyst import ClaudeAnalyst
    return ClaudeAnalyst(cfg.analyst.backend, cfg.analyst.model or None)


def run_day(cfg, feed, quiet=False, analyst=None, live=False):
    # live: True for real data (logs data/footprint_<date>.csv), or a file prefix such as "footprint_SIM"
    alert = Alerter(cfg.alerts, cfg.strategy.lot_size, quiet=quiet)
    strat = S.LiveStrategy(cfg.strategy, alert, analyst=analyst, review_every_min=cfg.analyst.review_every_min,
                           flow_log=live)
    for ev in feed:
        strat.on_event(ev)
    return strat


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s1 = sub.add_parser("snapshot"); s1.add_argument("csv"); s1.add_argument("--prev-close", type=float)
    s1.add_argument("--expiry-today", action="store_true")
    s2 = sub.add_parser("sim"); s2.add_argument("--seed", type=int, default=7); s2.add_argument("--days", type=int, default=1)
    s2.add_argument("--claude", action="store_true")
    s2.add_argument("--flow-log", action="store_true", help="save the simulated footprint to data/footprint_SIM_<date>.csv")
    s3 = sub.add_parser("login"); s3.add_argument("request_token")
    sub.add_parser("upstox-login")
    s5 = sub.add_parser("upstox-check"); s5.add_argument("--claude", action="store_true")
    s4 = sub.add_parser("live"); s4.add_argument("--broker", choices=["upstox", "kite"], default="upstox")
    s4.add_argument("--claude", action="store_true")
    a = ap.parse_args()
    cfg = Config()

    if a.cmd == "snapshot":
        chain = feeds.load_snapshot_csv(a.csv)
        footer = {"PCR": 0.82, "Max Pain": 25600, "ATM IV": 32.10, "IV percentile": "90 (Very High)"} \
            if "2026-11-23" in a.csv else None
        print(S.snapshot_report(chain, cfg.strategy, a.prev_close, a.expiry_today, footer))

    elif a.cmd == "sim":
        total, n = 0.0, 0
        for d in range(a.days):
            feed = feeds.SimulatedFeed(cfg.strategy, seed=a.seed + d, day=date(2026, 11, 25) + timedelta(days=d))
            strat = run_day(cfg, feed, quiet=a.days > 1, analyst=make_analyst(cfg, a.claude),
                            live="footprint_SIM" if a.flow_log else False)
            print(f"\n=== Simulated day {d + 1} (seed {a.seed + d}) ===")
            print(strat.summary(cfg.strategy.lot_size))
            for t in strat.trades:
                total += ((t.exit_price or t.entry) - t.entry) * cfg.strategy.lot_size
                n += 1
        if a.days > 1:
            print(f"\nALL DAYS: {n} trades, total P&L per lot Rs {total:+,.0f} (imaginary market, before charges)")

    elif a.cmd == "login":
        from kiteconnect import KiteConnect
        k = KiteConnect(api_key=cfg.kite.api_key)
        sess = k.generate_session(a.request_token, api_secret=cfg.kite.api_secret)
        with open(".kite_token", "w") as f:
            f.write(sess["access_token"])
        print("Access token saved to .kite_token (valid until tomorrow morning).")

    elif a.cmd == "upstox-login":
        import json, urllib.parse, urllib.request, webbrowser
        u = cfg.upstox
        if not (u.api_key and u.api_secret):
            sys.exit("Set UPSTOX_API_KEY and UPSTOX_API_SECRET first (see README).")
        url = ("https://api.upstox.com/v2/login/authorization/dialog?" +
               urllib.parse.urlencode({"response_type": "code", "client_id": u.api_key, "redirect_uri": u.redirect_uri}))
        print("Log in here (a browser should open):\n" + url)
        webbrowser.open(url)
        back = input("\nAfter login, paste the full address you were sent to (it contains ?code=...): ").strip()
        code = urllib.parse.parse_qs(urllib.parse.urlparse(back).query).get("code", [back])[0]
        data = urllib.parse.urlencode({"code": code, "client_id": u.api_key, "client_secret": u.api_secret,
                                       "redirect_uri": u.redirect_uri, "grant_type": "authorization_code"}).encode()
        try:
            resp = feeds.http_json("https://api.upstox.com/v2/login/authorization/token", data=data,
                                   headers={"Content-Type": "application/x-www-form-urlencoded"})
        except RuntimeError as e:
            sys.exit(f"Upstox refused the login: {e}\n"
                     "Check: API key/secret correct, redirect URL identical in the Upstox app and UPSTOX_REDIRECT_URI, "
                     "and the code used within a minute (it works only once).")
        tok = resp["access_token"]
        with open(".upstox_token", "w") as f:
            f.write(tok)
        print("Upstox token saved to .upstox_token (valid for today).")

    elif a.cmd == "upstox-check":
        # One-shot trial: works any time, even with the market closed (uses Upstox's latest data)
        token = cfg.upstox.access_token or (open(".upstox_token").read().strip()
                                            if os.path.exists(".upstox_token") else "")
        if not token:
            sys.exit("Run 'python main.py upstox-login' first (or set UPSTOX_ACCESS_TOKEN).")
        print("Connecting to Upstox...")
        feed = feeds.UpstoxFeed(cfg.strategy, token)
        print(f"  Option expiry: {feed.expiry} | Nifty futures: {feed.fut_key}")
        ev = feed.fetch()
        if not ev:
            sys.exit("Upstox returned no data. Send this output to Claude.")
        ch = ev["chain"]
        print(f"  India time {ev['ts']:%a %d %b %H:%M} | spot {ev['spot']:,.2f} | futures {ev['fut']:,.2f} | "
              f"futures VWAP {ev.get('fut_vwap_exchange')} | strikes received {len(ch.strikes)} | Upstox PCR {ev.get('pcr_upstox')}")
        atm = ch.strikes.get(ch.atm(cfg.strategy.strike_step), {})
        for s_ in ("CE", "PE"):
            l = atm.get(s_)
            if l:
                print(f"  ATM {ch.atm(cfg.strategy.strike_step)} {s_}: ltp {l.ltp} bid {l.bid} ask {l.ask} oi {l.oi} "
                      f"prev oi {l.oi_prev} iv {l.iv} delta {l.delta} theta {l.theta}")
        print()
        print(S.snapshot_report(ch, cfg.strategy, None,
                                expiry_today=(feed.expiry == feeds.today_ist().isoformat())))
        if a.claude or cfg.analyst.enabled:
            from claude_analyst import ClaudeAnalyst, market_summary
            strat = S.LiveStrategy(cfg.strategy, lambda *x, **k: None)
            strat.on_event(ev)
            print("\nAsking Claude (15-30 seconds)...")
            view = ClaudeAnalyst(cfg.analyst.backend, cfg.analyst.model or None).ask(
                market_summary(strat, ev, "trial run, market may be closed", None, cfg.strategy))
            for k in ("action", "side", "strike", "entry", "sl", "target", "trigger", "confidence", "reasoning", "risks"):
                print(f"  {k:<10}: {view.get(k)}")
        print("\nTrial check finished. This is a one-off reading, not a live trade alert.")

    elif a.cmd == "live":
        analyst = make_analyst(cfg, a.claude)
        if a.broker == "upstox":
            token = cfg.upstox.access_token or (open(".upstox_token").read().strip()
                                                if os.path.exists(".upstox_token") else "")
            if not token:
                sys.exit("Run 'python main.py upstox-login' first (or set UPSTOX_ACCESS_TOKEN).")
            run_day(cfg, feeds.UpstoxFeed(cfg.strategy, token), analyst=analyst, live=True)
        else:
            token = cfg.kite.access_token or (open(".kite_token").read().strip() if os.path.exists(".kite_token") else "")
            if not (cfg.kite.api_key and token):
                sys.exit("Set KITE_API_KEY and run 'python main.py login <request_token>' first.")
            run_day(cfg, feeds.KiteFeed(cfg.strategy, cfg.kite.api_key, token), analyst=analyst, live=True)


if __name__ == "__main__":
    main()
