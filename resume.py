"""Resume the whole trading day from 09:15 on every start / restart.

    1. RESTORE   what this desk saved earlier today (session_store.py: 1-min futures + spot, option-chain
                 snapshots, the footprint with real order flow, the trigger journal)
    2. BACKFILL  minutes nobody saved (the desk was off) from the Upstox 1-min candle APIs: futures (+OI), NIFTY 50
                 spot, and options at ATM +/-8 (rate-limited, cached). Greeks are computed with greeks.py. Order flow
                 for those minutes is an ESTIMATE from the candle (orderflow.estimate_from_candle), flagged.
                 The Simulator "backfills" by fast-forwarding its own synthetic day (MinuteAggregator).
    3. CATCH UP  replay the merged minutes, 09:15 -> now, through the strategy (candles, VWAP, opening range,
                 order flow), the market profile and the trade-trigger engine, with alerts, toasts and Claude off.
Nothing here raises to the collector: every failure becomes a note and the desk continues with what it has.
"""
from __future__ import annotations

import dataclasses
import json
import os
import time as _time
import urllib.parse
from datetime import date, datetime, time, timedelta
from typing import Callable, Dict, List, Optional, Tuple

import analytics as A
import greeks as G
import market_profile as MP
from orderflow import OrderFlow, estimate_from_candle
from session_store import Minute, SessionStore

INDEX_KEY = "NSE_INDEX|Nifty 50"


# ================================================================================================ Upstox backfill
class RateLimiter:
    def __init__(self, per_second: float = 5.0):
        self.gap, self.last = 1.0 / per_second, 0.0

    def wait(self):
        d = self.last + self.gap - _time.monotonic()
        if d > 0:
            _time.sleep(d)
        self.last = _time.monotonic()


def _parse(rows) -> Dict[datetime, list]:
    out = {}
    for r in rows or []:
        try:
            t = datetime.fromisoformat(str(r[0])).replace(tzinfo=None, second=0, microsecond=0)
            out[t] = [float(r[1]), float(r[2]), float(r[3]), float(r[4]),
                      float(r[5] or 0) if len(r) > 5 else 0.0, float(r[6]) if len(r) > 6 and r[6] is not None else None]
        except (ValueError, TypeError, IndexError):
            continue
    return out


def _cached_rows(token, key, day, today, cache_dir, last_needed: datetime, limiter: RateLimiter):
    """Option candles for one instrument, from data/session/<day>/options_backfill/ when the cache already covers
    the last minute needed, else from Upstox (and cached)."""
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, urllib.parse.quote(key, safe="") + ".json")
    try:
        with open(path, encoding="utf-8") as f:
            c = json.load(f)
        if c.get("complete") or c.get("covers", "") >= f"{last_needed:%H:%M}":
            return c["rows"], "cache"
    except (OSError, ValueError, KeyError):
        pass
    limiter.wait()
    rows, via = MP.fetch_candle_rows(token, key, day, today)
    last = max((str(r[0])[11:16] for r in rows), default="")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"key": key, "covers": last, "complete": day < today, "rows": rows}, f)
    except OSError:
        pass
    return rows, via


def upstox_backfill(token: str, feed, day: date, need: List[datetime], cache_dir: str, cfg, note=print,
                    prev_oi: Optional[Dict[Tuple[int, str], float]] = None, today: Optional[date] = None,
                    strikes_each_side: int = 8, per_second: float = 5.0) -> Tuple[Dict[datetime, Minute], List[str]]:
    """Minutes in `need` rebuilt from Upstox 1-min candles. -> ({minute: Minute}, problems)."""
    from feeds import today_ist
    today = today or today_ist()
    problems: List[str] = []
    if not need:
        return {}, problems
    limiter = RateLimiter(per_second)
    need = sorted(need)
    fut, spot = {}, {}
    try:
        limiter.wait()
        rows, via = MP.fetch_candle_rows(token, feed.fut_key, day, today)
        fut = _parse(rows)
        note(f"Backfill: {len(fut)} futures 1-min candles ({via})")
    except Exception as e:
        problems.append(f"futures candles: {e}")
    try:
        limiter.wait()
        rows, via = MP.fetch_candle_rows(token, INDEX_KEY, day, today)
        spot = _parse(rows)
        note(f"Backfill: {len(spot)} spot 1-min candles ({via})")
    except Exception as e:
        problems.append(f"spot candles: {e}")
    # options: ATM +/-8 at each needed minute (ATM from that minute's spot)
    step = cfg.strike_step
    strikes = set()
    for t in need:
        px = (spot.get(t) or [None] * 4)[3] or ((fut.get(t) or [None] * 4)[3])
        if px:
            atm = round(px / step) * step
            strikes.update(range(atm - strikes_each_side * step, atm + strikes_each_side * step + 1, step))
    opt: Dict[Tuple[int, str], List[Tuple[datetime, list]]] = {}
    if strikes:
        keys = {}
        try:
            keys = feed.option_keys()
        except Exception as e:
            problems.append(f"option contract list: {e}")
        missing, got = 0, 0
        for k in sorted(strikes):
            for side in ("CE", "PE"):
                ik = keys.get((k, side))
                if not ik:
                    missing += 1
                    continue
                try:
                    rows, _ = _cached_rows(token, ik, day, today, cache_dir, need[-1], limiter)
                    opt[(k, side)] = sorted(_parse(rows).items())
                    got += 1
                except Exception as e:
                    missing += 1
                    if len(problems) < 8:
                        problems.append(f"{k} {side} candles: {e}")
        note(f"Backfill: option candles for {got} contracts ({len(strikes)} strikes x CE/PE)"
             + (f", {missing} unavailable" if missing else ""))
    try:
        exp = datetime.combine(date.fromisoformat(str(feed.expiry)[:10]), time(15, 30))
    except Exception:
        exp = None
    out: Dict[datetime, Minute] = {}
    for t in need:
        f = fut.get(t)
        if not f:
            continue
        o, h, l, c, v, oi = f
        s = spot.get(t)
        sp = (s[0], s[1], s[2], s[3]) if s else None
        m = Minute(t, o, h, l, c, v, (h + l + c) / 3 * v, oi, spot=sp, source="backfill")
        spot_c = sp[3] if sp else None
        if spot_c and opt:
            m.chain = chain_from_candles(t, spot_c, opt, exp, cfg, prev_oi, strikes_each_side)
        out[t] = m
    return out, problems


def chain_from_candles(t: datetime, spot: float, opt: Dict[Tuple[int, str], List[Tuple[datetime, list]]],
                       expiry: Optional[datetime], cfg, prev_oi=None, each_side: int = 8) -> A.Chain:
    """Option chain at the CLOSE of minute t from 1-min option candles: ltp = the last close at or before t
    (carried forward if the contract didn't trade that minute), OI from the candle, Greeks from greeks.py.
    No bid / ask (unknown), so the chain is flagged estimated."""
    import bisect
    step = cfg.strike_step
    atm = round(spot / step) * step
    close_t = t + timedelta(minutes=1)
    yrs = max(((expiry - close_t).total_seconds() if expiry else 3 * 86400) / (365 * 86400), G.MIN_T)
    ch = A.Chain(spot=spot, estimated=True)
    for k in range(atm - each_side * step, atm + each_side * step + 1, step):
        legs = {}
        for side in ("CE", "PE"):
            series = opt.get((k, side))
            if not series:
                continue
            i = bisect.bisect_right([x[0] for x in series], t) - 1
            if i < 0:
                continue
            _, (o, h, l, c, v, oi) = series[i]
            g = G.full_greeks(c, spot, k, yrs, cfg.risk_free_rate, cfg.dividend_yield, side)
            legs[side] = A.Leg(ltp=c, oi=oi, oi_prev=(prev_oi or {}).get((k, side)), volume=v,
                               symbol=f"NIFTY {k} {side}", **g)
        if legs:
            ch.strikes[k] = legs
    return ch


# ================================================================================================ Simulator
class MinuteAggregator:
    """Turns simulator events (every few seconds) into closed Minute records, with REAL order flow (the same
    OrderFlow classification the live strategy runs), so fast-forwarding gives the same day as watching it."""

    def __init__(self, bucket_points: float = 5.0):
        self.flow = OrderFlow(bucket_points)
        self.cur: Optional[Minute] = None
        self.out: Dict[datetime, Minute] = {}

    def add(self, ev):
        ts = ev["ts"]
        t = ts.replace(second=0, microsecond=0)
        fb_closed = self.flow.on_event(ts, ev["fut"], ev.get("fut_vol", 0.0), ev.get("fut_bid"), ev.get("fut_ask"))
        if fb_closed is not None:
            self._attach(fb_closed)
        if self.cur is None or self.cur.t != t:
            if self.cur is not None:
                self.out[self.cur.t] = self.cur
            px = ev["fut"]
            self.cur = Minute(t, px, px, px, px, 0.0, 0.0, source="sim")
        m, px, vol, sp = self.cur, ev["fut"], ev.get("fut_vol", 0.0) or 0.0, ev["spot"]
        m.h, m.l, m.c = max(m.h, px), min(m.l, px), px
        m.v += vol
        m.pv += px * vol
        m.spot = (sp, sp, sp, sp) if m.spot is None else (m.spot[0], max(m.spot[1], sp), min(m.spot[2], sp), sp)
        m.chain = ev.get("chain")

    def _attach(self, fb):
        # the flow bar of minute M closes on the first tick of M+1, while M is still self.cur
        for m in [self.cur] + [self.out.get(t) for t in list(self.out)[-2:]]:
            if m is not None and m.hhmm == fb.start:
                m.flow = fb
                return

    def finish(self) -> Dict[datetime, Minute]:
        """Close the last minute (as the next tick would) and return every closed minute."""
        if self.cur is not None:
            if self.flow.cur is not None:
                self.flow.cur.cvd_end = self.flow.cvd
                self.cur.flow = self.flow.cur
            self.out[self.cur.t] = self.cur
            self.cur = None
        return self.out


# ================================================================================================ catch-up
@dataclasses.dataclass
class ResumeReport:
    day: date
    until: Optional[datetime] = None
    restored: list = dataclasses.field(default_factory=list)      # [(first, last)] minute ranges
    backfilled: list = dataclasses.field(default_factory=list)
    missing: list = dataclasses.field(default_factory=list)
    estimated_flow: list = dataclasses.field(default_factory=list)
    signals_restored: int = 0
    signals_replayed: int = 0
    problems: list = dataclasses.field(default_factory=list)
    source_label: str = "Upstox"
    done: bool = False
    is_today: bool = True

    def text(self) -> str:
        from session_store import fmt_runs
        what = "today" if self.is_today else f"last session {self.day:%d %b %Y}"
        parts = []
        if self.restored:
            parts.append(f"restored {fmt_runs(self.restored)}")
        if self.backfilled:
            parts.append(f"backfilled {fmt_runs(self.backfilled)} from {self.source_label}")
        if self.missing:
            parts.append(f"missing {fmt_runs(self.missing)}")
        if not parts:
            parts.append("nothing earlier to restore")
        s = f"Resuming {what}: " + ", ".join(parts) + ", replaying... " + ("done" if self.done else "")
        if self.done and (self.signals_restored or self.signals_replayed):
            s += f" ({self.signals_restored} triggers restored, {self.signals_replayed} found on catch-up)"
        return s

    def info(self, live_from: Optional[str]) -> dict:
        h = lambda rs: [[f"{a:%H:%M}", f"{b:%H:%M}"] for a, b in rs]
        return {"text": self.text(), "live_from": live_from, "restored": h(self.restored),
                "backfilled": h(self.backfilled), "missing": h(self.missing),
                "estimated": h(self.estimated_flow), "problems": self.problems[-5:]}


def _ticks(m: Minute):
    """A plausible price path inside a minute: open, the nearer extreme, the other extreme (close comes last)."""
    first, second = (m.l, m.h) if m.c >= m.o else (m.h, m.l)
    return [m.o, first, second]


def catch_up(minutes: List[Minute], strat, profile=None, bridge=None, store: Optional[SessionStore] = None,
             basis_updates_per_min: int = 1, progress: Optional[Callable[[int, int, Minute], None]] = None,
             stop=None, bucket: float = 5.0) -> Optional[dict]:
    """Replay closed minutes (time order) through the engines with alerts, toasts and Claude off.
    Returns the last replayed event (or None)."""
    from market_profile import Candle as PCandle
    alerter = getattr(strat, "alert", None)
    prev = (strat.replaying, getattr(alerter, "replay", False), getattr(bridge, "replay", False))
    strat.replaying = True
    if alerter is not None and hasattr(alerter, "replay"):
        alerter.replay = True
    if bridge is not None:
        bridge.set_replay(True)
    last_ev, last_chain, last_basis = None, None, None
    try:
        for i, m in enumerate(minutes):
            if stop is not None and stop.is_set():
                break
            close_t = m.t + timedelta(minutes=1)
            chain = m.chain or last_chain
            last_chain = chain
            if m.spot:
                spot_c = m.spot[3]
                last_basis = m.c - spot_c
            else:
                spot_c = m.c - (last_basis if last_basis is not None else 0.0)
            # order flow: saved / simulated bar, else an estimate from the candle; CVD kept continuous
            prev_cvd = strat.flow.cvd if strat.flow else 0.0
            fb = m.flow
            if fb is None:
                fb = estimate_from_candle(m.hhmm, m.o, m.h, m.l, m.c, m.v, prev_cvd, bucket)
            else:
                fb.cvd_end = prev_cvd + fb.delta
            # trade management inside the minute (trigger engine), before the minute closes
            eng = bridge.engine if bridge is not None else None
            if eng is not None and (eng.open_trades or eng.shadow_trades) and bridge.last_snap is not None:
                for k, px in enumerate(_ticks(m)):
                    snap = dataclasses.replace(bridge.last_snap, now=m.t + timedelta(seconds=15 * k + 5), fut=px,
                                               spot=px - (m.c - spot_c))
                    eng.on_snapshot(snap)
            candle = A.Candle(m.hhmm, m.o, m.h, m.l, m.c, m.v, m.pv)
            ev = {"ts": close_t, "spot": spot_c, "fut": m.c, "fut_vol": m.v, "fut_bid": None, "fut_ask": None,
                  "fut_oi": m.oi, "chain": chain or A.Chain(spot=spot_c), "replay": True}
            strat.replay_bar(ev, candle, fb if strat.flow else None)
            if strat.flow and not m.flow_saved and m.source != "saved":
                strat.flow._log(fb)                     # footprint CSV, with the "estimated" column
            p_levels = p_day = None
            if profile is not None:
                if m.spot:
                    profile.backfill([PCandle(m.t, *m.spot)])
                profile.now, profile.last_spot = close_t, spot_c
                try:
                    p_levels, p_day = profile.profile_levels(), profile.day_type_label
                except Exception:
                    pass
            if bridge is not None:
                for _ in range(max(basis_updates_per_min - 1, 0)):
                    bridge.engine.basis.update(spot_c, m.c)
                bridge.update(strat, ev, profile_levels=p_levels, day_type=p_day)
            if store is not None and m.source != "saved":
                store.write_minute(m)
            last_ev = ev
            if progress is not None:
                progress(i + 1, len(minutes), m)
    finally:
        strat.replaying = prev[0]
        if alerter is not None and hasattr(alerter, "replay"):
            alerter.replay = prev[1]
        if bridge is not None:
            bridge.set_replay(prev[2])
    return last_ev
