"""Market Profile (TPO, time at price) for NIFTY 50 SPOT, built from 1-minute candle highs and lows.

Pure Python: the analysis functions take candles and settings and can be tested without the app.
The Upstox loaders at the bottom (history + today's backfill, cached to data/profile_history/) are the only
I/O; every failure there is reported as text and never raised to the collector.

PRICE WORLD: every level here is in SPOT terms (strikes, OI walls). The price chart, VWAP, footprint and the
Trade Triggers engine use FUTURES. Convert with the live basis (triggers.Basis: futures - spot) before
comparing, e.g. VAH 25,950 spot + basis 120 = 26,070 futures. to_state() gives every level in both terms.

TPO rows: a row is a price bucket [p, p + row_size); it is labelled by its lower edge p.
Periods: A = 09:15-09:45, B = 09:45-10:15, ... M = 15:15-15:30 (partial), with the default 30 minutes.
Rule-based reading of the market for your own decisions. Not financial advice.
"""
from __future__ import annotations

import paths as P

import json
import math
import os
import random
import statistics
from collections import Counter
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, time, timedelta
from typing import Dict, List, Optional, Tuple

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
OPEN_MIN = 9 * 60 + 15                         # 09:15 IST in minutes after midnight
CLOSE_MIN = 15 * 60 + 30                       # 15:30 IST
HISTORY_DIR = P.data("profile_history")
INDEX_KEY = "NSE_INDEX|Nifty 50"


# =====================================================================================================
# Settings and inputs
# =====================================================================================================


@dataclass
class ProfileSettings:
    row_size: float = 5.0                      # points per TPO row (5 / 10 / 20)
    period_minutes: int = 30                   # one letter per 30 minutes
    value_area_pct: float = 0.70
    ib_minutes: int = 60                       # initial balance = 09:15-10:15 (periods A + B)
    composite_days: int = 5                    # previous days merged with today

    def key(self):
        return (float(self.row_size), int(self.period_minutes), round(float(self.value_area_pct), 3),
                int(self.ib_minutes), int(self.composite_days))


@dataclass
class Candle:
    """One 1-minute NIFTY 50 spot candle; t = candle start (India time, naive)."""
    t: datetime
    o: float
    h: float
    l: float
    c: float


def _m(t: datetime) -> int:
    """Minutes since 09:15."""
    return t.hour * 60 + t.minute - OPEN_MIN


def in_session(t: datetime) -> bool:
    return OPEN_MIN <= t.hour * 60 + t.minute < CLOSE_MIN


def letter(i: int) -> str:
    return LETTERS[i] if i < 26 else LETTERS[i % 26].lower()


def period_label(i: int, period_minutes: int = 30) -> str:
    a = OPEN_MIN + i * period_minutes
    b = min(a + period_minutes, CLOSE_MIN)
    return f"{letter(i)} {a // 60:02d}:{a % 60:02d}-{b // 60:02d}:{b % 60:02d}"


def resample(candles: List[Candle], minutes: int) -> List[Candle]:
    out: List[Candle] = []
    for c in candles:
        k = _m(c.t) // minutes
        start = c.t.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=OPEN_MIN + k * minutes)
        if out and out[-1].t == start:
            x = out[-1]
            x.h, x.l, x.c = max(x.h, c.h), min(x.l, c.l), c.c
        else:
            out.append(Candle(start, c.o, c.h, c.l, c.c))
    return out


# =====================================================================================================
# Core TPO maths (rows are integer indices: price = index * row_size)
# =====================================================================================================


def build_tpo(candles: List[Candle], row: float, period_minutes: int = 30):
    """-> (rows {idx: 'ABC...'}, periods {period_index: (low, high)}). Each period puts its letter once in
    every row between its low and high."""
    periods: Dict[int, List[float]] = {}
    for c in candles:
        i = max(0, _m(c.t) // period_minutes)
        p = periods.setdefault(i, [c.l, c.h])
        p[0], p[1] = min(p[0], c.l), max(p[1], c.h)
    rows: Dict[int, str] = {}
    for i in sorted(periods):
        lo, hi = periods[i]
        for r in range(int(math.floor(lo / row + 1e-9)), int(math.floor(hi / row + 1e-9)) + 1):
            rows[r] = rows.get(r, "") + letter(i)
    return rows, {i: tuple(v) for i, v in periods.items()}


def find_poc(counts: Dict[int, int], row: float, mid: Optional[float] = None) -> Optional[int]:
    """Row with the most TPOs; a tie goes to the row closest to the middle of the range."""
    if not counts:
        return None
    if mid is None:
        mid = (min(counts) + max(counts) + 1) * row / 2
    best = max(counts.values())
    ties = [i for i, n in counts.items() if n == best]
    return min(ties, key=lambda i: (abs(i * row + row / 2 - mid), i))


def value_area(counts: Dict[int, int], poc: int, pct: float = 0.70) -> Tuple[int, int]:
    """Start at the POC; repeatedly add the next two rows above or the next two below, whichever pair has more
    TPOs (both on a tie), until at least pct of all TPOs are inside. -> (val_idx, vah_idx)."""
    lo_lim, hi_lim = min(counts), max(counts)
    total = sum(counts.values())
    lo = hi = poc
    inside = counts.get(poc, 0)
    while inside < pct * total - 1e-9 and (lo > lo_lim or hi < hi_lim):
        up = [i for i in (hi + 1, hi + 2) if i <= hi_lim]
        dn = [i for i in (lo - 1, lo - 2) if i >= lo_lim]
        su = sum(counts.get(i, 0) for i in up) if up else -1
        sd = sum(counts.get(i, 0) for i in dn) if dn else -1
        if su > sd:
            hi = up[-1]; inside += su
        elif sd > su:
            lo = dn[-1]; inside += sd
        else:
            if up:
                hi = up[-1]; inside += max(su, 0)
            if dn:
                lo = dn[-1]; inside += max(sd, 0)
    return lo, hi


def _runs(idxs: List[int]) -> List[List[int]]:
    out: List[List[int]] = []
    for i in sorted(idxs):
        if out and i == out[-1][-1] + 1:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def structure(rows: Dict[int, str], row: float):
    """Single prints (internal), tails at the extremes, poor high / poor low."""
    if not rows:
        return {"single_prints": [], "tail_top": None, "tail_bottom": None, "poor_high": False, "poor_low": False}
    top, bot = max(rows), min(rows)
    cnt = {i: len(v) for i, v in rows.items()}

    def edge_run(start, step):
        run, i = [], start
        while i in cnt and cnt[i] == 1:
            run.append(i); i += step
        return run

    top_run, bot_run = edge_run(top, -1), edge_run(bot, +1)
    if len(top_run) == len(cnt):                       # a one-period profile is all single prints: no structure
        return {"single_prints": [], "tail_top": None, "tail_bottom": None, "poor_high": False, "poor_low": False}

    def tail(run):
        if not run:
            return None
        L = rows[run[0]]
        k = 0
        while k < len(run) and rows[run[k]] == L:
            k += 1
        part = run[:k]
        if len(part) < 2:
            return None
        return {"low": min(part) * row, "high": max(part) * row, "letter": L, "rows": len(part)}

    edge = set(top_run) | set(bot_run)
    singles = [i for i, n in cnt.items() if n == 1 and i not in edge]
    zones = []
    for run in _runs(singles):
        L = Counter(rows[i] for i in run).most_common(1)[0][0]
        zones.append({"low": run[0] * row, "high": run[-1] * row, "letter": L, "rows": len(run)})
    return {"single_prints": zones,
            "tail_top": tail(top_run), "tail_bottom": tail(bot_run),
            "poor_high": cnt.get(top, 0) >= 2 and cnt.get(top - 1, 0) >= 2,
            "poor_low": cnt.get(bot, 0) >= 2 and cnt.get(bot + 1, 0) >= 2}


# =====================================================================================================
# One day's profile
# =====================================================================================================


@dataclass
class DayProfile:
    day: date
    row: float
    rows: Dict[int, str]
    periods: Dict[int, Tuple[float, float]]
    open: float
    high: float
    low: float
    close: float
    poc: float
    vah: float
    val: float
    ib_high: Optional[float]
    ib_low: Optional[float]
    ib_complete: bool
    single_prints: List[dict] = field(default_factory=list)
    tail_top: Optional[dict] = None
    tail_bottom: Optional[dict] = None
    poor_high: bool = False
    poor_low: bool = False
    ib_break_up: Optional[str] = None           # "HH:MM" of the first trade above IBH
    ib_break_dn: Optional[str] = None
    last_time: Optional[str] = None

    @property
    def ib_range(self):
        return (self.ib_high - self.ib_low) if self.ib_high is not None else None

    @property
    def ext_up(self):
        return max(0.0, self.high - self.ib_high) if self.ib_high is not None else 0.0

    @property
    def ext_dn(self):
        return max(0.0, self.ib_low - self.low) if self.ib_low is not None else 0.0

    @property
    def counts(self):
        return {i: len(v) for i, v in self.rows.items()}


def analyse_day(candles: List[Candle], s: ProfileSettings, now: Optional[datetime] = None) -> Optional[DayProfile]:
    cs = sorted((c for c in candles if in_session(c.t)), key=lambda c: c.t)
    if not cs:
        return None
    row = float(s.row_size)
    rows, periods = build_tpo(cs, row, s.period_minutes)
    hi, lo = max(c.h for c in cs), min(c.l for c in cs)
    cnt = {i: len(v) for i, v in rows.items()}
    poc = find_poc(cnt, row, (hi + lo) / 2)
    val_i, vah_i = value_area(cnt, poc, s.value_area_pct)
    ib = [c for c in cs if _m(c.t) < s.ib_minutes]
    ib_hi = max(c.h for c in ib) if ib else None
    ib_lo = min(c.l for c in ib) if ib else None
    ib_done = (_m(cs[-1].t) >= s.ib_minutes - 1) or (now is not None and _m(now) >= s.ib_minutes)
    up = dn = None
    if ib_hi is not None:
        for c in cs:
            if _m(c.t) < s.ib_minutes:
                continue
            if up is None and c.h > ib_hi:
                up = f"{c.t:%H:%M}"
            if dn is None and c.l < ib_lo:
                dn = f"{c.t:%H:%M}"
    st = structure(rows, row)
    return DayProfile(day=cs[0].t.date(), row=row, rows=rows, periods=periods, open=cs[0].o, high=hi, low=lo,
                      close=cs[-1].c, poc=poc * row, vah=vah_i * row, val=val_i * row, ib_high=ib_hi, ib_low=ib_lo,
                      ib_complete=ib_done, ib_break_up=up, ib_break_dn=dn, last_time=f"{cs[-1].t:%H:%M}", **st)


# =====================================================================================================
# Open type, open location, day type, migration, composite
# =====================================================================================================


def open_location(today: DayProfile, y: Optional[DayProfile]) -> dict:
    if not y:
        return {"label": "no previous day", "outside_range": None}
    o = today.open
    where = ("ABOVE yesterday's value" if o > y.vah + y.row else "BELOW yesterday's value" if o < y.val
             else "INSIDE yesterday's value")
    outside = o > y.high or o < y.low
    return {"label": where, "outside_range": outside,
            "text": f"{where}{' and outside its range' if outside else ''} (open {o:,.1f}; y VA {y.val:,.0f}-"
                    f"{y.vah:,.0f}, range {y.low:,.0f}-{y.high:,.0f})"}


def open_type(candles: List[Candle], y: Optional[DayProfile] = None, now: Optional[datetime] = None,
              period_minutes: int = 30) -> dict:
    """Decided once period A is complete (09:45), from period A and its first three 5-minute bars."""
    cs = sorted((c for c in candles if in_session(c.t)), key=lambda c: c.t)
    A = [c for c in cs if _m(c.t) < period_minutes]
    done = any(_m(c.t) >= period_minutes for c in cs) or (now is not None and _m(now) >= period_minutes)
    if not A or not done:
        return {"type": "PENDING", "direction": None, "reason": "decided when period A closes (09:45)"}
    o = A[0].o
    hi, lo, cl = max(c.h for c in A), min(c.l for c in A), A[-1].c
    rng = hi - lo
    if rng <= 0:
        return {"type": "OPEN AUCTION", "direction": None, "reason": "no range in period A"}
    pos = (cl - lo) / rng
    tol, p1 = o * 0.0005, o * 0.001
    five = resample(A, 5)
    after_first = [c for c in A if _m(c.t) >= 5]
    refs = [x for x in ((y.vah, y.val, y.poc, y.high, y.low) if y else ()) if x]

    # OPEN DRIVE
    if lo >= o - tol and after_first and all(c.l > o + tol for c in after_first) and pos >= 0.7:
        return {"type": "OPEN DRIVE", "direction": "up",
                "reason": f"drove up from {o:,.0f}, never back to the open, A closed at {pos:.0%} of its range"}
    if hi <= o + tol and after_first and all(c.h < o - tol for c in after_first) and pos <= 0.3:
        return {"type": "OPEN DRIVE", "direction": "down",
                "reason": f"drove down from {o:,.0f}, never back to the open, A closed at {pos:.0%} of its range"}
    # OPEN TEST DRIVE: probe one way (>=0.1% or to a reference), reverse through the open, close in the far 30%
    early = five[:2]
    if early:
        e_lo, e_hi = min(c.l for c in early), max(c.h for c in early)
        if pos >= 0.7 and cl > o and (o - e_lo >= p1 or any(r < o and e_lo <= r + tol for r in refs)):
            return {"type": "OPEN TEST DRIVE", "direction": "up",
                    "reason": f"tested down to {e_lo:,.0f}, reversed through the open, A closed in its top 30%"}
        if pos <= 0.3 and cl < o and (e_hi - o >= p1 or any(r > o and e_hi >= r - tol for r in refs)):
            return {"type": "OPEN TEST DRIVE", "direction": "down",
                    "reason": f"tested up to {e_hi:,.0f}, reversed through the open, A closed in its bottom 30%"}
    # OPEN REJECTION REVERSE: the first 0.1% move is rejected, A closes beyond the open but not in the outer 30%
    first_up = next((k for k, c in enumerate(A) if c.h >= o + p1), None)
    first_dn = next((k for k, c in enumerate(A) if c.l <= o - p1), None)
    if first_up is not None and (first_dn is None or first_up < first_dn) and cl < o and pos > 0.3:
        return {"type": "OPEN REJECTION REVERSE", "direction": "down",
                "reason": f"up-move to {hi:,.0f} rejected, A closed below the open {o:,.0f}"}
    if first_dn is not None and (first_up is None or first_dn < first_up) and cl > o and pos < 0.7:
        return {"type": "OPEN REJECTION REVERSE", "direction": "up",
                "reason": f"down-move to {lo:,.0f} rejected, A closed above the open {o:,.0f}"}
    note = "A closed in the middle 40% of its range" if 0.3 <= pos <= 0.7 else "no drive pattern"
    return {"type": "OPEN AUCTION", "direction": None, "reason": f"rotated around the open {o:,.0f}; {note}"}


def day_type(p: DayProfile, avg_ib: Optional[float], last: Optional[float] = None,
             now: Optional[datetime] = None, period_minutes: int = 30) -> dict:
    """Label + one-line reason. Provisional before 11:15."""
    if now is None:                                   # no clock given: the end of the last candle
        now = datetime.combine(p.day, datetime.strptime(p.last_time or "09:15", "%H:%M").time()) + timedelta(minutes=1)
    t = now
    prov = (t.hour * 60 + t.minute) < 11 * 60 + 15
    out = {"label": "FORMING", "direction": None, "reason": "", "provisional": prov}
    if not p.ib_complete or not p.ib_range:
        out["reason"] = "initial balance (09:15-10:15) still forming"
        return out
    last = p.close if last is None else last
    ibr = p.ib_range
    xu, xd = p.ext_up / ibr, p.ext_dn / ibr
    rng = max(p.high - p.low, 1e-9)
    pos = (last - p.low) / rng
    med = statistics.median(len(v) for v in p.rows.values())
    ib_vs = (ibr / avg_ib) if avg_ib else None
    ib_txt = f"IB {ibr:.0f} pts" + (f" = {ib_vs:.1f}x 5-day avg" if ib_vs else "")

    def done(label, direction, reason):
        out.update(label=label, direction=direction, reason=reason)
        return out

    # DOUBLE DISTRIBUTION (after period C): two clusters split by 3+ single-print rows
    periods_done = len(p.periods) >= 4 or (len(p.periods) == 3 and (t.hour * 60 + t.minute) >= OPEN_MIN + 3 * period_minutes)
    if periods_done:
        cnt = p.counts
        for z in p.single_prints:
            if z["rows"] < 3:
                continue
            zl, zh = int(round(z["low"] / p.row)), int(round(z["high"] / p.row))
            above = max((n for i, n in cnt.items() if i > zh), default=0)
            below = max((n for i, n in cnt.items() if i < zl), default=0)
            if above >= 2 and below >= 2:
                d = "up" if last > z["high"] else "down"
                return done(f"DOUBLE DISTRIBUTION {d.upper()}", d,
                            f"Double distribution: {z['rows']} single-print rows {z['low']:,.0f}-{z['high'] + p.row:,.0f} "
                            f"split two clusters; price in the {'upper' if d == 'up' else 'lower'} one")
    # TREND
    for d, x, other, brk, at_edge in (("up", xu, xd, p.ib_break_up, pos >= 0.75),
                                      ("down", xd, xu, p.ib_break_dn, pos <= 0.25)):
        if x >= 1.0 and other < 0.1 and at_edge and med <= 3:
            edge = f"top {math.ceil((1 - pos) * 100)}%" if d == "up" else f"bottom {math.ceil(pos * 100)}%"
            return done(f"TREND {d.upper()}", d, f"Trend {d}: IB broken at {brk}, extension {x:.1f}x IB, price in "
                                                 f"{edge}, thin profile ({med:g} TPOs/row)")
    # NEUTRAL
    if xu >= 0.1 and xd >= 0.1:
        extreme = pos >= 0.75 or pos <= 0.25
        kind = "EXTREME" if extreme else "CENTRE"
        where = "near the high" if pos >= 0.75 else "near the low" if pos <= 0.25 else "mid-range"
        return done(f"NEUTRAL {kind}", ("up" if pos >= 0.75 else "down") if extreme else None,
                    f"Neutral {kind.lower()}: IB extended both ways (up {xu:.2f}x, down {xd:.2f}x), price {where}")
    # NORMAL VARIATION
    x, d = (xu, "up") if xu >= xd else (xd, "down")
    if x >= 0.25:
        why = f"extension {d} {x:.2f}x IB"
        if x >= 1.0:
            why += " (not a trend: " + ("price off the extreme" if not (pos >= 0.75 if d == "up" else pos <= 0.25)
                                        else f"thick profile, {med:g} TPOs/row") + ")"
        return done(f"NORMAL VARIATION {d.upper()}", d, f"Normal variation {d}: {why}; {ib_txt}")
    # NORMAL / NON-TREND
    if ib_vs is not None and ib_vs >= 1.2:
        return done("NORMAL", None, f"Normal: wide {ib_txt}, extension only {x:.2f}x IB")
    if ib_vs is not None and ib_vs < 0.6:
        return done("NON-TREND", None, f"Non-trend: narrow {ib_txt}, extension only {x:.2f}x IB")
    return done("NORMAL", None, f"Normal (balanced): IB holding, extension only {x:.2f}x IB; {ib_txt}")


def migration(today: DayProfile, y: Optional[DayProfile]) -> dict:
    if not y:
        return {"label": None, "bias": "no previous day"}
    if today.val > y.vah:
        lab, bias = "HIGHER", "bullish: value accepted above yesterday's value area"
    elif today.vah < y.val:
        lab, bias = "LOWER", "bearish: value accepted below yesterday's value area"
    elif today.vah <= y.vah and today.val >= y.val:
        lab, bias = "INSIDE", "neutral: balance inside yesterday's value; expect rotation, fade the edges"
    elif (today.vah + today.val) >= (y.vah + y.val):
        lab, bias = "OVERLAPPING-HIGHER", "mildly bullish: value overlapping but shifting higher"
    else:
        lab, bias = "OVERLAPPING-LOWER", "mildly bearish: value overlapping but shifting lower"
    return {"label": lab, "bias": bias}


def composite(profiles: List[DayProfile], row: float, pct: float = 0.70) -> Optional[dict]:
    """Merge several days' TPO counts into one profile (rows must use the same row size)."""
    tot: Dict[int, int] = {}
    for p in profiles:
        for i, v in p.rows.items():
            tot[i] = tot.get(i, 0) + len(v)
    if not tot:
        return None
    poc = find_poc(tot, row)
    lo, hi = value_area(tot, poc, pct)
    return {"rows": tot, "poc": poc * row, "vah": hi * row, "val": lo * row, "days": len(profiles)}


# =====================================================================================================
# Live object used by the collector
# =====================================================================================================


class MarketProfile:
    """Today's spot 1-min candles (backfill + live ticks) and previous days; analysis cached per closed minute."""

    def __init__(self, settings: Optional[ProfileSettings] = None, note=print):
        self.settings = settings or ProfileSettings()
        self.note = note
        self.history: Dict[date, List[Candle]] = {}
        self.candles: Dict[datetime, Candle] = {}      # today's CLOSED 1-min candles (and backfill)
        self.cur: Optional[Candle] = None              # forming minute
        self.day: Optional[date] = None
        self.errors: List[str] = []
        self.notes: List[str] = []
        self.source = ""
        self._key = None
        self._a: dict = {}
        self.last_spot: Optional[float] = None
        self.now: Optional[datetime] = None

    # ---------------- data in ----------------
    def set_history(self, days: Dict[date, List[Candle]]):
        self.history = {d: sorted(v, key=lambda c: c.t) for d, v in days.items() if v}
        self._key = None

    def backfill(self, candles: List[Candle]):
        for c in candles:
            if in_session(c.t):
                self.day = self.day or c.t.date()
                if c.t.date() == self.day:
                    self.candles[c.t] = c
        self._key = None

    def on_tick(self, ts: datetime, spot: float) -> bool:
        """Live spot price (India time). Returns True when a 1-minute candle closed."""
        if spot is None:
            return False
        self.last_spot, self.now = spot, ts
        if self.day != ts.date():
            if self.day is not None and self.candles:
                self.history[self.day] = sorted(self.candles.values(), key=lambda c: c.t)
            self.day, self.candles, self.cur, self._key = ts.date(), {}, None, None
        closed = False
        m = ts.replace(second=0, microsecond=0)
        if self.cur is not None and m != self.cur.t:
            self._close(self.cur)
            self.cur, closed = None, True
        if not in_session(ts):
            return closed
        if self.cur is None:
            self.cur = Candle(m, spot, spot, spot, spot)
        else:
            self.cur.h, self.cur.l, self.cur.c = max(self.cur.h, spot), min(self.cur.l, spot), spot
        return closed

    def _close(self, c: Candle):
        old = self.candles.get(c.t)
        if old:                                         # backfilled minute that live data also saw: merge
            c = Candle(c.t, old.o, max(old.h, c.h), min(old.l, c.l), c.c)
        self.candles[c.t] = c

    # ---------------- analysis ----------------
    def today_candles(self) -> List[Candle]:
        return sorted(self.candles.values(), key=lambda c: c.t)

    def prev_days(self) -> List[date]:
        return sorted(d for d in self.history if self.day is None or d < self.day)

    def analysis(self) -> dict:
        s = self.settings
        cs = self.today_candles()
        key = (s.key(), cs[-1].t if cs else None, len(cs), tuple(self.prev_days()))
        if key == self._key:
            return self._a
        prev = self.prev_days()[-max(int(s.composite_days), 1):]
        prev_p = [p for p in (analyse_day(self.history[d], s) for d in prev) if p]
        y = prev_p[-1] if prev_p else None
        now = self.now
        today = analyse_day(cs, s, now)
        ibs = [p.ib_range for p in prev_p if p.ib_range]
        avg_ib = statistics.median(ibs) if ibs else None
        a = {"today": today, "yesterday": y, "prev": prev_p, "avg_ib": avg_ib,
             "composite": composite(prev_p + ([today] if today else []), float(s.row_size), s.value_area_pct)}
        if today:
            a["open_type"] = open_type(cs, y, now, s.period_minutes)
            a["open_location"] = open_location(today, y)
            a["day_type"] = day_type(today, avg_ib, self.last_spot if self.last_spot else None, now, s.period_minutes)
            a["migration"] = migration(today, y)
        self._key, self._a = key, a
        return a

    @property
    def day_type_label(self) -> Optional[str]:
        dt = self.analysis().get("day_type")
        return dt["label"] if dt and dt["label"] != "FORMING" else None

    def profile_levels(self) -> List[dict]:
        """[{name, spot, kind}] for the Trade Triggers engine and the levels table. kind: support/resistance/magnet."""
        a = self.analysis()
        t, y, comp = a.get("today"), a.get("yesterday"), a.get("composite")
        px = self.last_spot if self.last_spot is not None else (t.close if t else None)
        L: List[dict] = []

        def add(name, spot, kind):
            if spot is not None:
                L.append({"name": name, "spot": round(float(spot), 2), "kind": kind})

        def side(spot):                                 # single prints / edges: resistance above price, support below
            return "resistance" if px is not None and spot > px else "support"

        if t:
            add("TPO POC", t.poc, "magnet"); add("TPO VAH", t.vah, "resistance"); add("TPO VAL", t.val, "support")
            if t.ib_complete:
                add("IB high", t.ib_high, "resistance"); add("IB low", t.ib_low, "support")
            for z in t.single_prints:
                rng = f"{z['low']:,.0f}-{z['high'] + t.row:,.0f}"
                add(f"Single prints {rng} low", z["low"], side(z["low"]))
                add(f"Single prints {rng} high", z["high"] + t.row, side(z["high"] + t.row))
            if t.poor_high:
                add("Poor high", t.high, "magnet")
            if t.poor_low:
                add("Poor low", t.low, "magnet")
            if t.tail_top:
                add("Top tail end", t.tail_top["low"], "resistance")
            if t.tail_bottom:
                add("Bottom tail end", t.tail_bottom["high"] + t.row, "support")
        if y:
            add("Yday TPO POC", y.poc, "magnet"); add("Yday TPO VAH", y.vah, "resistance")
            add("Yday TPO VAL", y.val, "support"); add("Yday high", y.high, "resistance")
            add("Yday low", y.low, "support")
        if comp and comp["days"] > 1:
            add("Composite POC", comp["poc"], "magnet"); add("Composite VAH", comp["vah"], "resistance")
            add("Composite VAL", comp["val"], "support")
        return L

    def summary(self) -> Optional[dict]:
        """Compact dict for the Claude analyst (all prices in SPOT)."""
        a = self.analysis()
        t, y, comp = a.get("today"), a.get("yesterday"), a.get("composite")
        if not t and not y:
            return None
        r = lambda x: round(x, 1) if x is not None else None
        out = {"prices_are": "NIFTY 50 SPOT (add the basis for futures)", "row_size": self.settings.row_size}
        if t:
            out.update({
                "day_type": a["day_type"]["label"], "day_type_reason": a["day_type"]["reason"],
                "day_type_provisional": a["day_type"]["provisional"],
                "open_type": f"{a['open_type']['type']} {a['open_type']['direction'] or ''}".strip(),
                "open_location": a["open_location"].get("text") or a["open_location"]["label"],
                "ib": {"high": r(t.ib_high), "low": r(t.ib_low), "range": r(t.ib_range), "avg_5d": r(a["avg_ib"]),
                       "complete": t.ib_complete},
                "extension_x_ib": {"up": round(t.ext_up / t.ib_range, 2) if t.ib_range else None,
                                   "down": round(t.ext_dn / t.ib_range, 2) if t.ib_range else None},
                "today": {"poc": t.poc, "vah": t.vah, "val": t.val, "high": t.high, "low": t.low},
                "va_migration": a["migration"],
                "single_prints": [[z["low"], z["high"] + t.row] for z in t.single_prints],
                "poor_high": t.poor_high, "poor_low": t.poor_low,
                "tails": {"top": bool(t.tail_top), "bottom": bool(t.tail_bottom)},
            })
        if y:
            out["yesterday"] = {"day": y.day.isoformat(), "poc": y.poc, "vah": y.vah, "val": y.val,
                                "high": y.high, "low": y.low}
        if comp:
            out["composite"] = {"days": comp["days"], "poc": comp["poc"], "vah": comp["vah"], "val": comp["val"]}
        return out

    # ---------------- for the page (JSON-friendly) ----------------
    def to_state(self, basis: Optional[float], spot: Optional[float] = None, fut: Optional[float] = None) -> dict:
        a = self.analysis()
        s = self.settings
        spot = spot if spot is not None else self.last_spot
        b = basis or 0.0

        def pj(p: Optional[DayProfile]):
            if not p:
                return None
            return {"day": p.day.isoformat(), "row": p.row, "rows": [[i * p.row, v] for i, v in sorted(p.rows.items())],
                    "open": p.open, "high": p.high, "low": p.low, "close": p.close,
                    "poc": p.poc, "vah": p.vah, "val": p.val, "ib_high": p.ib_high, "ib_low": p.ib_low,
                    "ib_range": p.ib_range, "ib_complete": p.ib_complete, "ext_up": p.ext_up, "ext_dn": p.ext_dn,
                    "single_prints": p.single_prints, "tail_top": p.tail_top, "tail_bottom": p.tail_bottom,
                    "poor_high": p.poor_high, "poor_low": p.poor_low, "last_time": p.last_time,
                    "letters": [period_label(i, s.period_minutes) for i in sorted(p.periods)]}

        comp = a.get("composite")
        levels = []
        for l in self.profile_levels():
            levels.append({**l, "fut": round(l["spot"] + b, 1) if basis is not None else None,
                           "distance": round(l["spot"] - spot, 1) if spot is not None else None})
        levels.sort(key=lambda l: abs(l["distance"]) if l["distance"] is not None else 1e9)
        return {"settings": asdict(s), "basis": basis, "spot": spot, "fut": fut, "source": self.source,
                "errors": self.errors[-5:], "notes": self.notes[-5:],
                "today": pj(a.get("today")), "yesterday": pj(a.get("yesterday")),
                "prev_days": [p.day.isoformat() for p in a.get("prev", [])],
                "avg_ib": a.get("avg_ib"),
                "composite": ({"rows": [[i * float(s.row_size), n] for i, n in sorted(comp["rows"].items())],
                               "poc": comp["poc"], "vah": comp["vah"], "val": comp["val"], "days": comp["days"]}
                              if comp else None),
                "sessions": self._sessions(a),
                "day_type": a.get("day_type"), "open_type": a.get("open_type"),
                "open_location": a.get("open_location"), "migration": a.get("migration"),
                "levels": levels, "candles_today": len(self.candles)}

    def _sessions(self, a: dict, candle_minutes: int = 5) -> List[dict]:
        """Previous days + today, each with its TPO rows and 5-min spot candles, for the price + profile chart.
        Candle times are minutes after 09:15. Today's forming minute is included in the candles (not the TPOs)."""
        out = []
        today = a.get("today")
        for p in a.get("prev", []) + ([today] if today else []):
            if p is today:
                cs = self.today_candles() + ([self.cur] if self.cur is not None and self.cur.t not in self.candles else [])
            else:
                cs = self.history.get(p.day, [])
            bars = resample([Candle(c.t, c.o, c.h, c.l, c.c) for c in cs], candle_minutes)
            out.append({"day": p.day.isoformat(), "today": p is today, "row": p.row,
                        "rows": [[i * p.row, v] for i, v in sorted(p.rows.items())],
                        "poc": p.poc, "vah": p.vah, "val": p.val, "high": p.high, "low": p.low,
                        "ib_high": p.ib_high, "ib_low": p.ib_low,
                        "candles": [[_m(c.t), round(c.o, 2), round(c.h, 2), round(c.l, 2), round(c.c, 2)] for c in bars]})
        return out

    # ---------------- loaders ----------------
    def load_upstox(self, token: str, today: date, backfill_today: bool = True):
        """Previous days (cached) and, unless the collector's resume does it, today's backfill. Never raises.
        today = the session day being shown."""
        self.day = today
        self.source = "Upstox (NSE_INDEX|Nifty 50, 1-min)"
        days, notes, errs = fetch_history(token, today, max(int(self.settings.composite_days), 5))
        self.set_history(days)
        self.notes += notes
        self.errors += errs
        if backfill_today:
            try:
                cs, via = fetch_intraday(token, today)
                self.backfill(cs)
                self.notes.append(f"today: {len(cs)} one-minute spot candles backfilled ({via})")
            except Exception as e:
                self.errors.append(f"today's backfill failed: {e}")
        for m in self.notes + self.errors:
            self.note("Market profile: " + m)

    def load_simulated(self, today: date, prev_close: float, seed: int = 0, days: int = 5):
        self.day = today
        self.source = "Simulator (synthetic previous days)"
        self.set_history(synthetic_history(today, prev_close, days, seed))
        self.notes.append(f"simulator: {len(self.history)} synthetic previous days")


# =====================================================================================================
# Upstox loaders (v3 candle API, v2 fallback) with a per-day cache
# =====================================================================================================


def _parse_rows(rows) -> Dict[date, List[Candle]]:
    out: Dict[date, List[Candle]] = {}
    for r in rows or []:
        try:
            t = datetime.fromisoformat(str(r[0])).replace(tzinfo=None)     # "2026-12-01T09:15:00+05:30" = IST
            c = Candle(t, float(r[1]), float(r[2]), float(r[3]), float(r[4]))
        except (ValueError, TypeError, IndexError):
            continue
        if in_session(t):
            out.setdefault(t.date(), []).append(c)
    for v in out.values():
        v.sort(key=lambda c: c.t)
    return out


def _get_candles(urls: List[Tuple[str, str]], token: str):
    """Try each (label, url) in turn. -> (rows, label). Raises with every failure reason if all fail."""
    from feeds import http_json                       # browser User-Agent, readable HTTP errors
    errs = []
    for label, url in urls:
        try:
            body = http_json(url, headers={"Authorization": f"Bearer {token}"}, timeout=20)
            if body.get("status") not in (None, "success"):
                raise RuntimeError(str(body)[:200])
            return (body.get("data") or {}).get("candles") or [], label
        except Exception as e:
            errs.append(f"{label}: {e}")
    raise RuntimeError(" | ".join(errs))


def fetch_candle_rows(token: str, key: str, day: date, today: Optional[date] = None):
    """Raw Upstox 1-minute candles [ts, o, h, l, c, volume, oi] for one instrument and one day, oldest first.
    Today: the intraday endpoint; an earlier day: the historical endpoint. v3 first, v2 as fallback.
    -> (rows, "v3 intraday" / "v2 historical" ...). Raises with every failure reason if all fail."""
    import urllib.parse
    k = urllib.parse.quote(key, safe="")
    if today is None:
        from feeds import today_ist
        today = today_ist()
    if day >= today:
        urls = [("v3 intraday", f"https://api.upstox.com/v3/historical-candle/intraday/{k}/minutes/1"),
                ("v2 intraday", f"https://api.upstox.com/v2/historical-candle/intraday/{k}/1minute")]
    else:
        d = day.isoformat()
        urls = [("v3 historical", f"https://api.upstox.com/v3/historical-candle/{k}/minutes/1/{d}/{d}"),
                ("v2 historical", f"https://api.upstox.com/v2/historical-candle/{k}/1minute/{d}/{d}")]
    rows, via = _get_candles(urls, token)
    rows = [r for r in rows if str(r[0])[:10] == day.isoformat()]
    rows.sort(key=lambda r: str(r[0]))
    return rows, via


def fetch_intraday(token: str, today: date, key: str = INDEX_KEY) -> Tuple[List[Candle], str]:
    rows, via = fetch_candle_rows(token, key, today, today)
    return _parse_rows(rows).get(today, []), via


def _cache_path(d: date, cache_dir: str) -> str:
    return os.path.join(cache_dir, f"{d.isoformat()}.json")


def save_day(d: date, candles: List[Candle], cache_dir: str = HISTORY_DIR):
    os.makedirs(cache_dir, exist_ok=True)
    with open(_cache_path(d, cache_dir), "w", encoding="utf-8") as f:
        json.dump({"date": d.isoformat(), "instrument": INDEX_KEY,
                   "candles": [[f"{c.t:%H:%M}", c.o, c.h, c.l, c.c] for c in candles]}, f)


def load_day(d: date, cache_dir: str = HISTORY_DIR) -> Optional[List[Candle]]:
    try:
        with open(_cache_path(d, cache_dir), encoding="utf-8") as f:
            js = json.load(f)
        return [Candle(datetime.combine(d, datetime.strptime(r[0], "%H:%M").time()), *map(float, r[1:5]))
                for r in js["candles"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cached_days(cache_dir: str = HISTORY_DIR) -> List[date]:
    out = []
    try:
        for n in os.listdir(cache_dir):
            try:
                out.append(date.fromisoformat(n[:10]))
            except ValueError:
                pass
    except OSError:
        pass
    return sorted(out)


def fetch_history(token: str, today: date, days: int = 5, key: str = INDEX_KEY, cache_dir: str = HISTORY_DIR):
    """Last `days` trading days before today. Each day is downloaded once and cached; the range is re-checked
    with Upstox at most once per day (marker file). -> ({date: candles}, notes, errors)."""
    import urllib.parse
    notes, errs = [], []
    have = [d for d in cached_days(cache_dir) if d < today]
    marker = os.path.join(cache_dir, "_checked.json")
    checked = None
    try:
        with open(marker, encoding="utf-8") as f:
            checked = json.load(f).get("checked_on")
    except (OSError, ValueError):
        pass
    prev_weekday = today - timedelta(days=1)
    while prev_weekday.weekday() >= 5:
        prev_weekday -= timedelta(days=1)
    complete = len(have) >= days and have[-1] >= prev_weekday
    if not complete and checked != today.isoformat():
        k = urllib.parse.quote(key, safe="")
        to_d, from_d = (today - timedelta(days=1)).isoformat(), (today - timedelta(days=days * 2 + 6)).isoformat()
        try:
            rows, via = _get_candles(
                [("v3", f"https://api.upstox.com/v3/historical-candle/{k}/minutes/1/{to_d}/{from_d}"),
                 ("v2", f"https://api.upstox.com/v2/historical-candle/{k}/1minute/{to_d}/{from_d}")], token)
            got = {d: v for d, v in _parse_rows(rows).items() if d < today}
            new = [d for d in sorted(got) if d not in have and len(got[d]) >= 30]
            for d in new:
                save_day(d, got[d], cache_dir)
            os.makedirs(cache_dir, exist_ok=True)
            with open(marker, "w", encoding="utf-8") as f:
                json.dump({"checked_on": today.isoformat()}, f)
            notes.append(f"history: {len(got)} days from Upstox {via}, {len(new)} newly cached")
        except Exception as e:
            errs.append(f"previous days could not be fetched ({e}); using {len(have)} cached day(s)")
    else:
        notes.append(f"history: using cache ({len(have)} days)")
    out = {}
    for d in [d for d in cached_days(cache_dir) if d < today][-days:]:
        cs = load_day(d, cache_dir)
        if cs:
            out[d] = cs
    return out, notes, errs


# =====================================================================================================
# Simulator: synthetic previous days (so the tab works on weekends)
# =====================================================================================================


def synthetic_history(today: date, end_close: float, days: int = 5, seed: int = 0) -> Dict[date, List[Candle]]:
    rng = random.Random(seed * 7919 + 17)
    ds, d = [], today
    while len(ds) < days:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            ds.append(d)
    ds.sort()
    out: Dict[date, List[Candle]] = {}
    px = end_close
    for d in ds:
        px += rng.gauss(0, 40)
        drift = rng.choice([0.0, 0.0, 0.35, -0.35, 0.15, -0.15])
        cs = []
        for i in range(375):
            o = px
            path = [px := px + drift + rng.gauss(0, 3.2) for _ in range(4)]
            cs.append(Candle(datetime.combine(d, time(9, 15)) + timedelta(minutes=i), o, max([o] + path),
                             min([o] + path), path[-1]))
        out[d] = cs
    shift = end_close - out[ds[-1]][-1].c                  # make the last synthetic close = the simulator's prev close
    for cs in out.values():
        for c in cs:
            c.o += shift; c.h += shift; c.l += shift; c.c += shift
    return out
