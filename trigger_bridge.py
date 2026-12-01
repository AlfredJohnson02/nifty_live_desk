"""Feeds the Live Desk's data into the Trade Triggers engine (triggers.py) and packs its output for the page.

The collector calls TriggerBridge.update(strat, ev) on every poll (Upstox live and the Simulator). The bridge
  * builds CLOSED 5-min futures bars from the desk's 1-min candles (+ order-flow delta / CVD),
    plus any 1-min candles backfilled from Upstox at start-up (so the opening range is complete),
  * keeps 15 minutes of option-chain history for PCR / OI changes,
  * maps the option chain into triggers.ChainContext (spot terms),
  * calls engine.on_snapshot() and returns a JSON-friendly dict that state.py puts in the live state.
triggers.py itself is not changed.
"""
from collections import deque
from datetime import datetime, timedelta, time as dtime, date
from typing import Dict, List, Optional

import analytics as A
import triggers as T

JOURNAL = "data/trade_triggers.jsonl"


def _hhmm_to_dt(day: date, hhmm: str) -> datetime:
    h, m = map(int, hhmm[:5].split(":"))
    return datetime.combine(day, dtime(h, m))


def value_area_from_candles(candles, bucket=5.0, pct=0.70):
    """POC / VAH / VAL from OHLCV candles: each candle's volume is spread evenly over the price buckets it covered."""
    prof: Dict[float, float] = {}
    for (o, h, l, c, v) in candles:
        if not v:
            continue
        lo, hi = int(l // bucket), int(h // bucket)
        n = hi - lo + 1
        for b in range(lo, hi + 1):
            prof[b * bucket] = prof.get(b * bucket, 0.0) + v / n
    if not prof:
        return None
    prices = sorted(prof)
    poc = max(prof, key=prof.get)
    total, i = sum(prof.values()), prices.index(poc)
    lo = hi = i
    inside = prof[poc]
    while inside < pct * total and (lo > 0 or hi < len(prices) - 1):
        up = prof[prices[hi + 1]] if hi < len(prices) - 1 else -1
        dn = prof[prices[lo - 1]] if lo > 0 else -1
        if up >= dn:
            hi += 1; inside += up
        else:
            lo -= 1; inside += dn
    return {"poc": poc, "vah": prices[hi], "val": prices[lo]}


class TriggerBridge:
    def __init__(self, cfg: Optional[T.TriggerConfig] = None, journal_path: Optional[str] = JOURNAL,
                 strike_step: int = 50, note=print):
        self.cfg = cfg or T.TriggerConfig()
        self.note = note
        self.step = strike_step
        self.events: List[dict] = []                 # recent engine events, for page toasts
        self.engine = T.TriggerEngine(self.cfg, journal_path=journal_path, on_signal=self._on_event)
        self.hist: deque = deque()                   # (ts, {(k, side): oi}, pcr, oi_by_side_near_atm)
        self.backfill: Dict[str, tuple] = {}         # "HH:MM" -> (o, h, l, c, v) from Upstox intraday API
        self.prev: dict = {}                         # prev_high / prev_low / prev_close / prev_vah / prev_val
        self.fut_expiry: Optional[datetime] = None
        self.opt_expiry: Optional[date] = None
        self.last_snap: Optional[T.Snapshot] = None

    # ------------------------------------------------------------------ engine callback
    def _on_event(self, event: str, sig: T.Signal):
        self.events.append({"event": event, "id": sig.id, "time": datetime.now().strftime("%H:%M:%S"),
                            "text": f"{event}: {sig.strategy} {'CE' if sig.direction == 'LONG' else 'PE'} "
                                    f"{sig.option or ''} [{sig.status}]"})
        self.events = self.events[-30:]

    # ------------------------------------------------------------------ start-up (Upstox only)
    def load_upstox(self, feed, token):
        """Previous-day levels and today's 1-min backfill from the Upstox candle APIs. Failures are non-fatal."""
        import urllib.parse
        from feeds import http_json, today_ist
        hdr = {"Authorization": f"Bearer {token}"}
        key = urllib.parse.quote(feed.fut_key, safe="")
        self.fut_expiry = getattr(feed, "fut_expiry", None)
        try:
            self.opt_expiry = date.fromisoformat(str(feed.expiry)[:10])
        except Exception:
            self.opt_expiry = None
        today = today_ist()
        # previous trading day (1-min futures candles over the last 7 days, keep the latest date before today)
        try:
            url = (f"https://api.upstox.com/v2/historical-candle/{key}/1minute/"
                   f"{(today - timedelta(days=1)).isoformat()}/{(today - timedelta(days=7)).isoformat()}")
            rows = (http_json(url, headers=hdr, timeout=20).get("data") or {}).get("candles") or []
            by_day: Dict[str, list] = {}
            for r in rows:
                by_day.setdefault(str(r[0])[:10], []).append(r)
            if by_day:
                d = max(by_day)
                rs = sorted(by_day[d], key=lambda r: r[0])
                va = value_area_from_candles([(r[1], r[2], r[3], r[4], r[5]) for r in rs]) or {}
                self.prev = {"prev_high": max(r[2] for r in rs), "prev_low": min(r[3] for r in rs),
                             "prev_close": rs[-1][4], "prev_vah": va.get("vah"), "prev_val": va.get("val")}
                self.note(f"Triggers: previous day {d} futures H {self.prev['prev_high']:,.0f} "
                          f"L {self.prev['prev_low']:,.0f} VAH {va.get('vah')} VAL {va.get('val')}")
        except Exception as e:
            self.note(f"Triggers: previous-day candles unavailable ({e}); S6 and previous-day levels skipped")
        # today's candles so far (if the app started after 09:15)
        try:
            url = f"https://api.upstox.com/v2/historical-candle/intraday/{key}/1minute"
            rows = (http_json(url, headers=hdr, timeout=20).get("data") or {}).get("candles") or []
            for r in rows:
                if str(r[0])[:10] == today.isoformat():
                    self.backfill[str(r[0])[11:16]] = (r[1], r[2], r[3], r[4], r[5] or 0)
            if self.backfill:
                self.note(f"Triggers: backfilled {len(self.backfill)} one-minute futures candles from "
                          f"{min(self.backfill)}")
        except Exception as e:
            self.note(f"Triggers: intraday backfill unavailable ({e})")

    # ------------------------------------------------------------------ data mapping
    def _bars_5m(self, strat, now: datetime):
        """Closed 5-min futures bars for today (backfill + live 1-min candles), and a VWAP over the same data."""
        day = now.date()
        live = {c.start: (c.o, c.h, c.l, c.c, c.v) for c in strat.fut.candles}     # closed 1-min candles only
        flow = {b.start: b for b in (strat.flow.bars if strat.flow else [])}
        mins = sorted(set(self.backfill) | set(live))
        last_bf = max(self.backfill) if self.backfill else ""
        ones, cvd, pv, vv = [], 0.0, 0.0, 0.0
        for m in mins:
            # exchange backfill is complete; the first live minute may be partial (app started mid-minute)
            use_bf = m in self.backfill and (m < last_bf or m not in live)
            o, h, l, c, v = self.backfill[m] if use_bf else live[m]
            fb = flow.get(m)
            d = fb.delta if fb else 0.0
            cvd = fb.cvd_end if fb else cvd + d
            ones.append(T.Bar(_hhmm_to_dt(day, m), o, h, l, c, v or 0.0, d, cvd))
            pv += c * (v or 0.0); vv += (v or 0.0)
        bars = T.resample_to_5min(ones, self.cfg.bar_minutes)
        if bars and bars[-1].t + timedelta(minutes=self.cfg.bar_minutes) > now:
            bars = bars[:-1]                                                        # still forming
        vwap = strat.fut.vwap if not self.backfill else (pv / vv if vv else strat.fut.vwap)
        return bars, vwap

    def _chain_ctx(self, ch: A.Chain, now: datetime) -> Optional[T.ChainContext]:
        if not ch or not ch.strikes:
            return None
        oi = {(k, s): (l[s].oi or 0) for k, l in ch.strikes.items() for s in ("CE", "PE") if s in l}
        pcr = A.pcr(ch)
        self.hist.append((now, oi, pcr))
        while self.hist and (now - self.hist[0][0]) > timedelta(minutes=15, seconds=30):
            self.hist.popleft()
        old = self.hist[0] if self.hist and (now - self.hist[0][0]) >= timedelta(minutes=5) else None
        atm = ch.atm(self.step)
        shift = None
        if old:
            shift = 0.0
            for k in range(atm - 3 * self.step, atm + 3 * self.step + 1, self.step):
                shift += (oi.get((k, "PE"), 0) - old[1].get((k, "PE"), 0)) - (oi.get((k, "CE"), 0) - old[1].get((k, "CE"), 0))
        quotes = {}
        for k, legs in ch.strikes.items():
            for s, l in legs.items():
                if l.ltp is None:
                    continue
                iv = (l.iv * 100 if l.iv and l.iv < 3 else l.iv) or 0.0
                dl = l.delta
                if dl is None or abs(dl) >= 0.99:
                    iv = 0.0                                  # Upstox expiry-day quirk: engine skips iv == 0
                quotes[(k, s)] = T.OptionQuote(k, s, l.ltp, l.bid, l.ask, dl, l.theta, iv, l.oi,
                                               (oi.get((k, s), 0) - old[1].get((k, s), 0)) if old else None)
        cw, pw = A.oi_walls(ch, "CE", 1), A.oi_walls(ch, "PE", 1)
        return T.ChainContext(spot=ch.spot, call_wall=cw[0][0] if cw else None, put_wall=pw[0][0] if pw else None,
                              max_pain=A.max_pain(ch), pcr=pcr,
                              pcr_chg_15m=(pcr - old[2]) if (old and pcr is not None and old[2] is not None) else None,
                              oi_shift_15m=shift, is_expiry=(self.opt_expiry == now.date()), quotes=quotes)

    # ------------------------------------------------------------------ every poll
    def update(self, strat, ev) -> dict:
        now = ev["ts"]
        bars, vwap = self._bars_5m(strat, now)
        va = (strat.flow.value_area() if strat.flow else None) or {}
        snap = T.Snapshot(now=now, fut=ev["fut"], spot=ev["spot"], bars=bars, vwap=vwap,
                          poc=va.get("poc"), vah=va.get("vah"), val=va.get("val"),
                          fut_expiry=self.fut_expiry, chain=self._chain_ctx(strat.chain, now), **self.prev)
        self.engine.on_snapshot(snap)
        self.last_snap = snap
        return self.pack(snap)

    def pack(self, snap: T.Snapshot) -> dict:
        e = self.engine
        sigs = []
        for g in e.signals[::-1]:
            d = g.to_json()
            d["card"] = e.trade_card(g)
            sigs.append(d)
        act = None
        if e.active:
            act = e.active.to_json()
            act["card"] = e.trade_card(e.active)
            act["premium_now"] = e.premium_now(e.active, snap.fut)
        ch = snap.chain
        walls = []
        if ch and e.basis.value is not None:
            for name, k in (("Call wall", ch.call_wall), ("Put wall", ch.put_wall), ("Max pain", ch.max_pain)):
                if k:
                    walls.append({"name": name, "spot": k, "fut": round(e.basis.to_fut(k), 1)})
        return {"fut": snap.fut, "spot": snap.spot,
                "basis": round(e.basis.value, 1) if e.basis.value is not None else None,
                "basis_raw": round(e.basis.raw, 1) if e.basis.raw is not None else None,
                "basis_warning": e.basis.warning,
                "active": act, "signals": sigs,
                "levels": e.levels_table(snap) if e.basis.value is not None else [],
                "walls": walls, "events": self.events[-30:], "journal": self.engine.journal_path,
                "candles_5m": [{"t": f"{x.t:%H:%M}", "o": x.o, "h": x.h, "l": x.l, "c": x.c, "v": x.v}
                               for x in snap.bars],
                "bars_5m": len(snap.bars), "backfilled": len(self.backfill),
                "prev_day": bool(self.prev),
                "config": {"rr_t1": self.cfg.rr_t1, "rr_t2": self.cfg.rr_t2,
                           "max_trades": self.cfg.max_trades_per_day,
                           "last_entry": self.cfg.no_entries_after.strftime("%H:%M"),
                           "expiry_last_entry": self.cfg.expiry_no_entries_after.strftime("%H:%M")}}
