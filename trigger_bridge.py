"""Feeds the Live Desk's data into the Trade Triggers engine (triggers.py) and packs its output for the page.

The collector calls TriggerBridge.update(strat, ev) on every poll (Upstox live and the Simulator). The bridge
  * builds CLOSED 5-min futures bars from the desk's 1-min candles (+ order-flow delta / CVD). After a start or
    restart the collector replays the whole day from 09:15 first (resume.py), so these candles start at 09:15,
  * keeps 15 minutes of option-chain history for PCR / OI changes,
  * maps the option chain into triggers.ChainContext (spot terms),
  * calls engine.on_snapshot() and returns a JSON-friendly dict that state.py puts in the live state.
"""
import paths as P
from collections import deque
from datetime import datetime, timedelta, time as dtime, date
from typing import Dict, List, Optional

import os

import analytics as A
import paper_results as PR
import triggers as T

JOURNAL = P.data("trade_triggers.jsonl")


def results_path_for(journal_path: Optional[str]) -> Optional[str]:
    """data/trade_triggers.jsonl -> data/daily_results.csv; data/trade_triggers_SIM.jsonl -> data/daily_results_SIM.csv"""
    if not journal_path:
        return None
    base = os.path.basename(journal_path)
    suffix = base[len("trade_triggers"):-len(".jsonl")] if base.startswith("trade_triggers") else ""
    return os.path.join(os.path.dirname(journal_path), f"daily_results{suffix}.csv")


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
                 strike_step: int = 50, note=print, session_key: str = "LIVE", alert_cfg=None,
                 results_path: Optional[str] = "auto"):
        self.cfg = cfg or T.TriggerConfig()
        self.note = note
        self.step = strike_step
        self.events: List[dict] = []                 # recent engine events, for page toasts
        self.replay = False                          # True during a catch-up: no events / toasts
        self.alert_cfg = alert_cfg                   # config.AlertConfig: end-of-day email (ALERTS_DRY_RUN=0)
        self.engine = T.TriggerEngine(self.cfg, journal_path=journal_path, on_signal=self._on_event,
                                      results_path=results_path_for(journal_path) if results_path == "auto"
                                      else results_path, on_day_end=self._on_day_end)
        self.engine.session_key = session_key
        self.contract: dict = {}                     # futures contract feeding the engine: name, key, expiry
        self.day_summary: Optional[str] = None       # end-of-day text, shown on screen
        self.hist: deque = deque()                   # (ts, {(k, side): oi}, pcr, oi_by_side_near_atm)
        self.backfill: Dict[str, tuple] = {}         # "HH:MM" -> (o, h, l, c, v) from Upstox intraday API
        self.prev: dict = {}                         # prev_high / prev_low / prev_close / prev_vah / prev_val
        self.fut_expiry: Optional[datetime] = None
        self.opt_expiry: Optional[date] = None
        self.last_snap: Optional[T.Snapshot] = None

    # ------------------------------------------------------------------ engine callback
    def set_replay(self, on: bool):
        """Catch-up mode: signals found are marked origin REPLAY and raise no events (so no toasts)."""
        self.replay = bool(on)
        self.engine.origin = "REPLAY" if on else "LIVE"

    def _on_day_end(self, rep: dict):
        """After the 15:20 square-off: the summary on screen; one email if configured and ALERTS_DRY_RUN=0.
        Never during a catch-up replay (a restart after hours rebuilds the day silently)."""
        day = self.engine.day
        self.day_summary = PR.summary_text(rep, day, self.engine.session_key)
        if self.engine.journal_path:                 # archive the finished day for the History tab (never raises)
            import history_store as HS
            built = HS.archive_after_session(self.engine.journal_path, day)
            if built:
                self.note(f"Triggers: history archived for {', '.join(built)}")
        self.note(f"Triggers: end of day {day}: net Rs {T.inr(rep['net'], sign=True)} from {rep['trades']} trades"
                  + (f" (results row in {self.engine.results_path})" if self.engine.results_path else ""))
        if self.replay:
            return
        a = self.alert_cfg
        if a is None or a.dry_run or not (a.email_to and a.gmail_user and a.gmail_app_password):
            return
        try:
            from alerts import Alerter
            subject = (f"Paper-trading test {day}: NET Rs {T.inr(rep['net'], sign=True)} "
                       f"({rep['trades']} trades, {rep['wins']}W/{rep['losses']}L)")
            html = "<pre style='font-family:Consolas,monospace;font-size:13px'>" + self.day_summary + "</pre>"
            Alerter(a, self.cfg.lot_size, quiet=True)._email(subject, self.day_summary, html)
            self.note("Triggers: end-of-day summary emailed")
        except Exception as e:
            self.note(f"Triggers: end-of-day email failed ({e})")

    def _on_event(self, event: str, sig: T.Signal):
        if self.replay:
            return
        self.events.append({"event": event, "id": sig.id, "time": datetime.now().strftime("%H:%M:%S"),
                            "text": f"{event}: {sig.strategy} {'CE' if sig.direction == 'LONG' else 'PE'} "
                                    f"{sig.option or ''} [{sig.status}]"})
        self.events = self.events[-30:]

    # ------------------------------------------------------------------ start-up (Upstox only)
    def load_upstox(self, feed, token, day: Optional[date] = None):
        """Previous-day levels from the Upstox candle API (today's minutes are restored / backfilled and replayed
        by resume.py). day = the session being shown (default today). Failures are non-fatal."""
        import urllib.parse
        from feeds import http_json, today_ist
        hdr = {"Authorization": f"Bearer {token}"}
        key = urllib.parse.quote(feed.fut_key, safe="")
        self.fut_expiry = getattr(feed, "fut_expiry", None)
        self.contract = {"name": getattr(feed, "fut_symbol", None) or feed.fut_key, "key": feed.fut_key,
                         "expiry": self.fut_expiry.strftime("%d %b %Y") if self.fut_expiry else None}
        try:
            self.opt_expiry = date.fromisoformat(str(feed.expiry)[:10])
        except Exception:
            self.opt_expiry = None
        today = day or today_ist()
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
        return T.ChainContext(estimated=bool(getattr(ch, "estimated", False)),
                              spot=ch.spot, call_wall=cw[0][0] if cw else None, put_wall=pw[0][0] if pw else None,
                              max_pain=A.max_pain(ch), pcr=pcr,
                              pcr_chg_15m=(pcr - old[2]) if (old and pcr is not None and old[2] is not None) else None,
                              oi_shift_15m=shift, is_expiry=(self.opt_expiry == now.date()), quotes=quotes)

    # ------------------------------------------------------------------ every poll
    def update(self, strat, ev, profile_levels=None, day_type=None) -> dict:
        """profile_levels / day_type: optional Market Profile inputs (SPOT levels, converted inside the engine)."""
        now = ev["ts"]
        bars, vwap = self._bars_5m(strat, now)
        va = (strat.flow.value_area() if strat.flow else None) or {}
        snap = T.Snapshot(now=now, fut=ev["fut"], spot=ev["spot"], bars=bars, vwap=vwap,
                          poc=va.get("poc"), vah=va.get("vah"), val=va.get("val"),
                          fut_expiry=self.fut_expiry, chain=self._chain_ctx(strat.chain, now),
                          profile_levels=profile_levels, day_type=day_type, **self.prev)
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
        opens = []
        for g in e.open_trades[::-1]:                 # newest first
            d = g.to_json()
            d["card"] = e.trade_card(g)
            bid, est = e.option_bid(g, snap)
            d["premium_now"], d["premium_est"] = bid, est
            if bid is not None and g.lots and g.fill_entry is not None:
                d["pnl_now"] = round((bid - self.cfg.slippage_points - g.fill_entry) * g.lots * (g.lot_size or self.cfg.lot_size), 0)
            d["live_pts"] = round((snap.fut - g.fut_entry) * (1 if g.direction == "LONG" else -1), 1)
            opens.append(d)
        act = opens[0] if opens else None             # backward compatibility: the most recent open trade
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
                "active": act, "open_trades": opens, "signals": sigs,
                "summary_today": T.strategy_summary(sigs, self.cfg.disabled_strategies),
                "report_today": PR.day_report(sigs, self.cfg, snap.now),
                "day": str(e.day) if e.day else None, "session": e.session_key,
                "results_csv": e.results_path, "day_summary": self.day_summary,
                "contract": self.contract,
                "levels": e.levels_table(snap) if e.basis.value is not None else [],
                "walls": walls, "events": self.events[-30:], "journal": self.engine.journal_path,
                "candles_5m": [{"t": f"{x.t:%H:%M}", "o": x.o, "h": x.h, "l": x.l, "c": x.c, "v": x.v}
                               for x in snap.bars],
                "bars_5m": len(snap.bars), "backfilled": len(self.backfill),
                "prev_day": bool(self.prev), "day_type": snap.day_type,
                "config": config_dict(self.cfg)}


def config_dict(cfg: T.TriggerConfig) -> dict:
    """The settings the Trade Triggers tab displays."""
    return {"rr_t1": cfg.rr_t1, "rr_t2": cfg.rr_t2, "use_t2": cfg.use_t2, "testing_mode": cfg.testing_mode,
            "max_trades": cfg.eff("max_trades_per_day"), "max_capital": cfg.max_capital_per_day,
            "capital_target": cfg.capital_target, "capital_buffer_max": cfg.capital_buffer_max,
            "slippage_points": cfg.slippage_points, "disabled": list(cfg.disabled_strategies or ()),
            "last_entry": cfg.entry_cutoff(False).strftime("%H:%M"),
            "expiry_last_entry": cfg.entry_cutoff(True).strftime("%H:%M"),
            "square_off": cfg.square_off_time().strftime("%H:%M"), "lot_size": cfg.lot_size}


def toast_groups(signals: List[dict], seen: set, now_hhmm: Optional[str] = None, max_age_min: int = 15) -> Dict[str, list]:
    """New signals to announce, grouped by candle time ("HH:MM" -> [signal, ...]), oldest first. Marks every
    signal as seen. Signals found on catch-up (origin REPLAY), restored ones older than max_age_min, and anything
    already seen never raise a toast."""
    out: Dict[str, list] = {}
    for g in signals[::-1]:                          # signals arrive newest first
        if g["id"] in seen:
            continue
        seen.add(g["id"])
        if g.get("origin", "LIVE") != "LIVE":
            continue
        hhmm = g["created"][11:16]
        if now_hhmm:
            age = (int(now_hhmm[:2]) * 60 + int(now_hhmm[3:5])) - (int(hhmm[:2]) * 60 + int(hhmm[3:5]))
            if age > max_age_min:
                continue
        out.setdefault(hhmm, []).append(g)
    return out
