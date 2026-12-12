"""Data sources. Each live-style feed yields events:
    {"ts": datetime, "spot": float, "fut": float, "fut_vol": float (volume since last event),
     "fut_buy_qty": float, "fut_sell_qty": float, "chain": analytics.Chain,
     "chain_wide": analytics.Chain (optional: same legs, wider strike range, for the option chain tab only)}
SimulatedFeed = imaginary market for testing.  KiteFeed = real Zerodha data (needs Kite Connect).
load_snapshot_csv = a one-off chain, e.g. typed in from a Kite screenshot.
"""
import csv
import math
import random
from datetime import datetime, timedelta, date, timezone

import analytics as A
import greeks as G
from config import StrategyConfig, STRIKES_EACH_SIDE

IST_OPEN = (9, 15)
IST_CLOSE = (15, 30)
IST = timezone(timedelta(hours=5, minutes=30))     # India has no daylight saving


def now_ist() -> datetime:
    """Current India time (naive), whatever time zone the PC is set to (e.g. Sydney)."""
    return datetime.now(IST).replace(tzinfo=None)


def today_ist() -> date:
    return now_ist().date()


UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NiftyOptionsAssistant/0.3"


def http_json(url, data=None, headers=None, timeout=15):
    """GET/POST returning JSON. On an HTTP error, raise with the server's own message (not just '403')."""
    import json, urllib.error, urllib.request
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"HTTP {e.code} from {url.split('?')[0]}: {body}") from None


# ------------------------------------------------------------------ snapshot CSV
def load_snapshot_csv(path) -> A.Chain:
    chain = A.Chain(spot=0.0)
    with open(path) as f:
        rows = [r for r in csv.DictReader(line for line in f if not line.startswith("#"))]

    def num(r, k):
        v = (r.get(k) or "").strip()
        return float(v) if v else None

    for r in rows:
        k = int(float(r["strike"]))
        legs = {}
        for s, p in (("CE", "ce_"), ("PE", "pe_")):
            oi, chg = num(r, p + "oi_lakh"), num(r, p + "oi_chg_pct")
            iv = num(r, p + "iv")
            legs[s] = A.Leg(ltp=num(r, p + "ltp"), oi=oi,
                            oi_prev=(oi / (1 + chg / 100)) if oi is not None and chg is not None else None,
                            iv=iv / 100 if iv is not None else None, delta=num(r, p + "delta"),
                            theta=num(r, p + "theta"), vega=num(r, p + "vega"), gamma=num(r, p + "gamma"),
                            symbol=f"NIFTY {k} {s}")
        chain.strikes[k] = legs
    chain.spot = A.implied_spot(chain) or 0.0
    return chain


# ------------------------------------------------------------------ simulated market
class SimulatedFeed:
    """An imaginary Nifty session with trend phases, OI writing that follows the trend, order-book
    imbalance and bid/ask spreads. Prices come from Black-Scholes with a volatility smile."""

    def __init__(self, cfg: StrategyConfig, start_spot=25_877.0, prev_close=25_800.6, days_to_expiry=2.0,
                 seed=None, step_seconds=15, strikes_each_side=12, day=date(2026, 11, 25)):
        self.cfg, self.rng = cfg, random.Random(seed)
        self.spot, self.prev_close = start_spot, prev_close
        self.dte, self.step, self.n = days_to_expiry, step_seconds, strikes_each_side
        self.day = day
        self.base_iv = 0.135
        atm0 = round(prev_close / cfg.strike_step) * cfg.strike_step
        self.strikes = [atm0 + i * cfg.strike_step for i in range(-self.n - 6, self.n + 7)]
        # previous-day OI: calls heavier above, puts heavier below, round strikes bigger
        self.oi_prev, self.oi = {}, {}
        for k in self.strikes:
            rnd = 1.8 if k % 500 == 0 else 1.3 if k % 100 == 0 else 1.0
            dist = (k - prev_close) / cfg.strike_step
            ce = 4e6 * rnd * math.exp(-((dist - 4) / 6) ** 2) + 2e5
            pe = 4e6 * rnd * math.exp(-((dist + 4) / 6) ** 2) + 2e5
            self.oi_prev[(k, "CE")], self.oi_prev[(k, "PE")] = ce, pe
            self.oi[(k, "CE")], self.oi[(k, "PE")] = ce, pe
        self.trend, self.trend_left = 0.0, 0
        self.px_prev = {}          # (strike, side) -> option "previous close", set on the first tick (display only)

    def _years_left(self, ts):
        close = ts.replace(hour=15, minute=30, second=0)
        return max((self.dte * 24 * 3600 + (close - ts).total_seconds()) / (365 * 24 * 3600), G.MIN_T)

    def _iv(self, k):
        m = (k - self.spot) / self.spot
        return self.base_iv + 0.9 * m * m * 100 * 0.02 + (0.012 if m < 0 else 0.0) * min(1, abs(m) * 100)

    def __iter__(self):
        cfg, rng = self.cfg, self.rng
        ts = datetime.combine(self.day, datetime.min.time()).replace(hour=IST_OPEN[0], minute=IST_OPEN[1])
        end = ts.replace(hour=IST_CLOSE[0], minute=IST_CLOSE[1])
        basis = 60.0
        while ts <= end:
            # regime: pick a new trend every 10-40 minutes
            if self.trend_left <= 0:
                self.trend = rng.choice([0, 0, 1, -1, 1.6, -1.6]) * self.spot * 0.00006
                self.trend_left = rng.randint(40, 160)
            self.trend_left -= 1
            move = self.trend + rng.gauss(0, self.spot * 0.00022)
            self.spot += move
            fut = self.spot + basis
            vol = max(0.0, rng.lognormvariate(8.3, 0.5) * (1 + 6 * abs(move) / (self.spot * 0.00022 * 3)))
            tilt = max(-0.6, min(0.6, self.trend / (self.spot * 0.00006) * 0.25 + rng.gauss(0, 0.08)))
            buy_q = 1.5e6 * (1 + tilt)
            sell_q = 1.5e6 * (1 - tilt)

            # OI flow follows the trend: up = put writing + call covering near ATM, down = the reverse
            atm = round(self.spot / cfg.strike_step) * cfg.strike_step
            for k in self.strikes:
                near = math.exp(-((k - atm) / (cfg.strike_step * 3)) ** 2)
                d = self.trend / (self.spot * 0.00006) if self.trend else 0.0
                base = 9000 * near
                self.oi[(k, "PE")] = max(1e4, self.oi[(k, "PE")] + base * (0.4 + 0.8 * d) + rng.gauss(0, 2000))
                self.oi[(k, "CE")] = max(1e4, self.oi[(k, "CE")] + base * (0.4 - 0.8 * d) + rng.gauss(0, 2000))

            t = self._years_left(ts)
            chain = A.Chain(spot=self.spot)
            wide = A.Chain(spot=self.spot)             # option chain tab only (same legs, more strikes)
            n_wide = max(self.n, STRIKES_EACH_SIDE)
            for k in self.strikes:
                if abs(k - atm) > n_wide * cfg.strike_step:
                    continue
                core = abs(k - atm) <= self.n * cfg.strike_step   # the strategy's strikes (draw from rng as before)
                legs = {}
                for s in ("CE", "PE"):
                    iv = self._iv(k)
                    px = max(0.05, G.bs_price(self.spot, k, t, iv, cfg.risk_free_rate, cfg.dividend_yield, s))
                    px = round(px * 20) / 20
                    # display-only strikes use a fixed spread so the seeded random sequence (the day) is unchanged
                    frac = rng.uniform(0.0008, 0.003) if core else 0.002
                    half = max(0.05, round(px * frac * 20) / 20)
                    g = G.full_greeks(px, self.spot, k, t, cfg.risk_free_rate, cfg.dividend_yield, s)
                    if (k, s) not in self.px_prev:     # yesterday's close ~ price at the previous close spot
                        self.px_prev[(k, s)] = round(max(0.05, G.bs_price(
                            self.prev_close, k, t + 1 / 365, iv, cfg.risk_free_rate, cfg.dividend_yield, s)) * 20) / 20
                    oi_k, oi_p = self.oi[(k, s)], self.oi_prev[(k, s)]
                    legs[s] = A.Leg(ltp=px, bid=round(px - half, 2), ask=round(px + half, 2),
                                    oi=oi_k, oi_prev=oi_p,
                                    volume=round(3 * abs(oi_k - oi_p) + 0.02 * oi_p),   # synthetic, deterministic
                                    buy_qty=1e5 * (1 + (tilt if s == "CE" else -tilt)),
                                    sell_qty=1e5 * (1 - (tilt if s == "CE" else -tilt)),
                                    symbol=f"NIFTY {k} {s}", prev_close=self.px_prev[(k, s)], **g)
                wide.strikes[k] = legs
                if core:
                    chain.strikes[k] = legs
            yield {"ts": ts, "spot": self.spot, "fut": fut, "fut_vol": vol,
                   "fut_bid": round(fut - 0.05, 2), "fut_ask": round(fut + 0.05, 2),
                   "fut_buy_qty": buy_q, "fut_sell_qty": sell_q, "chain": chain, "chain_wide": wide}
            ts += timedelta(seconds=self.step)


# ------------------------------------------------------------------ Zerodha Kite Connect (live)
class KiteFeed:
    """Real-time feed from Zerodha Kite Connect (paid 'Connect' plan, Rs 500/month).
    NOT YET TESTED against a live account: written to the Kite Connect v3 / KiteTicker docs.

    Morning routine: log in at kite.login_url(), copy request_token, run main.py login <token>,
    which stores the access token for the day (tokens expire every morning).
    """

    INDEX_TOKEN = 256265            # NSE: NIFTY 50

    def __init__(self, cfg: StrategyConfig, api_key, access_token, strikes_each_side=12, poll_seconds=1.0):
        from kiteconnect import KiteConnect, KiteTicker      # pip install kiteconnect
        self.cfg, self.n, self.poll = cfg, strikes_each_side, poll_seconds
        self.kite = KiteConnect(api_key=api_key)
        self.kite.set_access_token(access_token)
        self.ticker = KiteTicker(api_key, access_token)
        self.ticks = {}
        self.prev_vol = None
        self._setup_instruments()

    def _setup_instruments(self):
        nfo = self.kite.instruments("NFO")
        nifty = [i for i in nfo if i["name"] == "NIFTY"]
        today = today_ist()
        opt_exp = min(i["expiry"] for i in nifty if i["instrument_type"] in ("CE", "PE") and i["expiry"] >= today)
        fut_exp = min(i["expiry"] for i in nifty if i["instrument_type"] == "FUT" and i["expiry"] >= today)
        self.expiry = opt_exp
        self.fut = next(i for i in nifty if i["instrument_type"] == "FUT" and i["expiry"] == fut_exp)
        spot = self.kite.ltp(["NSE:NIFTY 50"])["NSE:NIFTY 50"]["last_price"]
        atm = round(spot / self.cfg.strike_step) * self.cfg.strike_step
        lo, hi = atm - self.n * self.cfg.strike_step, atm + self.n * self.cfg.strike_step
        self.opts = {i["instrument_token"]: i for i in nifty
                     if i["expiry"] == opt_exp and i["instrument_type"] in ("CE", "PE") and lo <= i["strike"] <= hi}
        # previous-day OI for change-in-OI: daily candle with oi=True
        self.oi_prev = {}
        frm = today - timedelta(days=7)
        for tok in self.opts:
            try:
                c = self.kite.historical_data(tok, frm, today - timedelta(days=1), "day", oi=True)
                self.oi_prev[tok] = c[-1]["oi"] if c else None
            except Exception:
                self.oi_prev[tok] = None
        self.tokens = [self.INDEX_TOKEN, self.fut["instrument_token"]] + list(self.opts)

    def _start(self):
        def on_ticks(ws, ticks):
            for t in ticks:
                self.ticks[t["instrument_token"]] = t

        def on_connect(ws, resp):
            ws.subscribe(self.tokens)
            ws.set_mode(ws.MODE_FULL, self.tokens)

        self.ticker.on_ticks, self.ticker.on_connect = on_ticks, on_connect
        self.ticker.connect(threaded=True)

    def __iter__(self):
        import time
        self._start()
        t_exp = datetime.combine(self.expiry, datetime.min.time()).replace(hour=15, minute=30)
        while True:
            time.sleep(self.poll)
            now = now_ist()
            if (now.hour, now.minute) > IST_CLOSE:
                break
            idx, fut = self.ticks.get(self.INDEX_TOKEN), self.ticks.get(self.fut["instrument_token"])
            if not idx or not fut:
                continue
            spot = idx["last_price"]
            vol = fut.get("volume_traded", 0)
            dv = 0 if self.prev_vol is None else max(0, vol - self.prev_vol)
            self.prev_vol = vol
            t = max((t_exp - now).total_seconds() / (365 * 24 * 3600), G.MIN_T)
            chain = A.Chain(spot=spot)
            for tok, ins in self.opts.items():
                tk = self.ticks.get(tok)
                if not tk:
                    continue
                d = tk.get("depth") or {}
                bid = d.get("buy", [{}])[0].get("price") or None
                ask = d.get("sell", [{}])[0].get("price") or None
                g = G.full_greeks(tk["last_price"], spot, ins["strike"], t, self.cfg.risk_free_rate,
                                  self.cfg.dividend_yield, ins["instrument_type"])
                leg = A.Leg(ltp=tk["last_price"], oi=tk.get("oi"), oi_prev=self.oi_prev.get(tok),
                            volume=tk.get("volume_traded"), bid=bid, ask=ask,
                            buy_qty=tk.get("total_buy_quantity"), sell_qty=tk.get("total_sell_quantity"),
                            depth=d, token=tok, symbol=ins["tradingsymbol"], **g)
                chain.strikes.setdefault(int(ins["strike"]), {})[ins["instrument_type"]] = leg
            fd = fut.get("depth") or {}
            yield {"ts": now, "spot": spot, "fut": fut["last_price"], "fut_vol": dv,
                   "fut_bid": (fd.get("buy") or [{}])[0].get("price") or None,
                   "fut_ask": (fd.get("sell") or [{}])[0].get("price") or None,
                   "fut_buy_qty": fut.get("total_buy_quantity"), "fut_sell_qty": fut.get("total_sell_quantity"),
                   "chain": chain}


# ------------------------------------------------------------------ Upstox (live, free API)
class UpstoxFeed:
    """Live data from the free Upstox API by polling (simple and robust):
      - option chain every `poll` seconds: LTP, volume, OI, previous OI, best bid/ask with quantity,
        and Upstox's own Greeks (delta, gamma, theta, vega, IV)
      - Nifty futures full quote: LTP, volume, VWAP (average_price), OI, total buy/sell quantity, 5-level depth
    NOT YET TESTED against a live account: written to Upstox API v2 docs (option/chain, market-quote/quotes).
    Since the WebSocket upgrade this is the FALLBACK (and a sidebar choice): ws_feed.py streams the same data.
    """
    BASE = "https://api.upstox.com/v2"
    INDEX_KEY = "NSE_INDEX|Nifty 50"
    INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"

    def __init__(self, cfg: StrategyConfig, access_token, poll_seconds=None, strikes_each_side=12, expiry=None):
        import os
        poll_seconds = poll_seconds or float(os.getenv("UPSTOX_POLL_SEC", "2"))   # 1 = finer order flow
        self.cfg, self.token, self.poll, self.n = cfg, access_token, poll_seconds, strikes_each_side
        self.expiry = expiry or self._nearest_expiry()
        self.fut_key = self._nearest_future_key()
        self.prev_vol = None
        self.opt_keys = {}                     # (strike, "CE"/"PE") -> Upstox instrument key (seen in the chain)

    def option_keys(self):
        """{(strike, side): instrument_key} for every strike of the current expiry (Upstox /option/contract),
        merged with the keys seen in the live chain. Used to backfill option candles after a restart."""
        out = dict(self.opt_keys)
        try:
            for d in self._get("/option/contract", instrument_key=self.INDEX_KEY, expiry_date=self.expiry) or []:
                if d.get("instrument_type") in ("CE", "PE") and d.get("instrument_key"):
                    out[(int(float(d["strike_price"])), d["instrument_type"])] = d["instrument_key"]
        except Exception:
            pass
        return out

    def _get(self, path, **params):
        import urllib.parse
        url = f"{self.BASE}{path}?{urllib.parse.urlencode(params)}"
        body = http_json(url, headers={"Authorization": f"Bearer {self.token}"}, timeout=10)
        if body.get("status") != "success":
            raise RuntimeError(f"Upstox error on {path}: {body}")
        return body["data"]

    def _nearest_expiry(self):
        data = self._get("/option/contract", instrument_key=self.INDEX_KEY)
        exps = sorted({d["expiry"] for d in data if d.get("expiry") and d["expiry"] >= today_ist().isoformat()})
        return exps[0]

    def _nearest_future_key(self):
        """The NEAREST monthly Nifty futures contract that has not expired (compared by India date: the expiring
        contract stays selected until its expiry day ends). Sets fut_expiry (15:30 IST), fut_symbol and fut_notes."""
        import gzip, json, urllib.request
        req = urllib.request.Request(self.INSTRUMENTS_URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            rows = json.loads(gzip.decompress(r.read()))
        return self._pick_future(rows, today_ist())

    def _pick_future(self, rows, today):
        def exp_date(x):
            try:
                return datetime.fromtimestamp(int(x["expiry"]) / 1000, IST).date()
            except Exception:
                return None
        futs = [x for x in rows if x.get("segment") == "NSE_FO" and x.get("instrument_type") == "FUT"
                and (x.get("underlying_symbol") == "NIFTY" or x.get("name") == "NIFTY"
                     or str(x.get("trading_symbol", "")).upper().startswith("NIFTY FUT"))
                and x.get("underlying_key", "NSE_INDEX|Nifty 50") == "NSE_INDEX|Nifty 50"
                and exp_date(x) is not None and exp_date(x) >= today]
        if not futs:
            raise RuntimeError("no live Nifty futures contract in the Upstox instrument list")
        futs.sort(key=exp_date)
        best = futs[0]
        d = exp_date(best)
        self.fut_expiry = datetime.combine(d, datetime.min.time()).replace(hour=15, minute=30)
        self.fut_symbol = best.get("trading_symbol") or best.get("tradingsymbol") or best["instrument_key"]
        self.fut_notes = [f"Futures contract: {self.fut_symbol} ({best['instrument_key']}), expiry {d:%a %d %b %Y}; "
                          "candidates: " + ", ".join(f"{x.get('trading_symbol') or x['instrument_key']} "
                                                     f"{exp_date(x):%d %b}" for x in futs[:3])]
        return best["instrument_key"]

    @staticmethod
    def _leg(side_data, kind, k):
        md, g = side_data.get("market_data", {}), side_data.get("option_greeks", {})
        iv = g.get("iv")
        return A.Leg(ltp=md.get("ltp"), oi=md.get("oi"), oi_prev=md.get("prev_oi"), volume=md.get("volume"),
                     bid=md.get("bid_price") or None, ask=md.get("ask_price") or None,
                     buy_qty=md.get("bid_qty"), sell_qty=md.get("ask_qty"),
                     iv=(iv / 100 if iv and iv > 3 else iv), delta=g.get("delta"), gamma=g.get("gamma"),
                     theta=g.get("theta"), vega=g.get("vega"), symbol=f"NIFTY {k} {kind}",
                     prev_close=md.get("close_price") or None)

    def chain_rows(self):
        """The raw /option/chain rows of the expiry (every strike). ws_feed.py calls this every 5 minutes for the
        fields the WebSocket does not stream (previous-day OI, previous close, PCR)."""
        return self._get("/option/chain", instrument_key=self.INDEX_KEY, expiry_date=self.expiry)

    def chains_from_rows(self, rows, spot, overlay=None):
        """(chain ATM +/- n strikes for the engines, wide chain for the option chain tab) from /option/chain rows.
        overlay(strike, side, leg) -> leg lets the WebSocket replace a leg's live fields."""
        atm = round(spot / self.cfg.strike_step) * self.cfg.strike_step
        chain = A.Chain(spot=spot)
        wide = A.Chain(spot=spot)                  # option chain tab only: same legs, more strikes
        n_wide = max(self.n, STRIKES_EACH_SIDE)
        for r in rows:                             # /option/chain returns every strike of the expiry
            k = int(r["strike_price"])
            if abs(k - atm) > n_wide * self.cfg.strike_step:
                continue
            legs = {"CE": self._leg(r.get("call_options", {}), "CE", k),
                    "PE": self._leg(r.get("put_options", {}), "PE", k)}
            if overlay is not None:
                legs = {sd: overlay(k, sd, lg) for sd, lg in legs.items()}
            wide.strikes[k] = legs
            if abs(k - atm) > self.n * self.cfg.strike_step:
                continue
            chain.strikes[k] = legs
            for side, part in (("CE", "call_options"), ("PE", "put_options")):
                ik = (r.get(part) or {}).get("instrument_key")
                if ik:
                    self.opt_keys[(k, side)] = ik
        return chain, wide

    def fetch(self):
        """One poll: the option chain + Nifty futures quote, as an event (None if Upstox gave nothing)."""
        now = now_ist()
        rows = self._get("/option/chain", instrument_key=self.INDEX_KEY, expiry_date=self.expiry)
        q = self._get("/market-quote/quotes", instrument_key=self.fut_key)
        spot = rows[0]["underlying_spot_price"] if rows else None
        fq = next(iter(q.values())) if q else {}
        if not spot or not fq:
            return None
        chain, wide = self.chains_from_rows(rows, spot)
        vol = fq.get("volume") or 0
        dv = 0 if self.prev_vol is None else max(0, vol - self.prev_vol)
        self.prev_vol = vol
        depth = fq.get("depth") or {}
        fbid = ((depth.get("buy") or [{}])[0] or {}).get("price") or None
        fask = ((depth.get("sell") or [{}])[0] or {}).get("price") or None
        return {"ts": now, "spot": spot, "fut": fq.get("last_price"), "fut_vol": dv,
                "fut_bid": fbid, "fut_ask": fask,
                "fut_vwap_exchange": fq.get("average_price"), "fut_close": (fq.get("ohlc") or {}).get("close"),
                "fut_buy_qty": fq.get("total_buy_quantity"), "fut_sell_qty": fq.get("total_sell_quantity"),
                "fut_oi": fq.get("oi"), "fut_depth": fq.get("depth"), "pcr_upstox": rows[0].get("pcr") if rows else None, "chain": chain,
                "chain_wide": wide}

    def __iter__(self):
        import time
        while True:
            now = now_ist()
            if (now.hour, now.minute) > IST_CLOSE:
                print("Market closed for the day (after 15:30 IST). Stopping.")
                break
            try:
                ev = self.fetch()
            except Exception as e:
                print(f"  ! Upstox poll failed: {e}")
                time.sleep(self.poll)
                continue
            if ev:
                yield ev
            time.sleep(self.poll)
