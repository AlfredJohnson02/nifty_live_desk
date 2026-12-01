"""
Trade Triggers: 10 rule-based 5-minute setups for Nifty options buyers, with futures/spot basis correction.

Self-contained: no imports from the Live Desk. The Live Desk feeds it data; it returns signals and manages them.

KEY IDEA - two price worlds:
  * The price chart, VWAP, POC, value area, footprint, opening range = Nifty FUTURES prices.
  * Option strikes, OI walls, max pain = Nifty SPOT prices.
  * Futures trade above spot by the "basis" (about +110 to +120 points on 1 Dec 2026, December contract).
  Every level is therefore held in BOTH terms (Level.fut, Level.spot) using the live, smoothed basis, so a
  futures candle can be compared with an OI wall, and a futures stop/target can be turned into an option plan.
  Points MOVED are the same in both worlds (basis is near-constant intraday); only the LEVELS differ.

Rule-based tool for your own decisions. Not financial advice. Paper trade before using real money.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, asdict
from datetime import datetime, time, timedelta
from typing import Callable, Dict, List, Optional, Tuple

# =====================================================================================================
# Settings
# =====================================================================================================


@dataclass
class TriggerConfig:
    bar_minutes: int = 5
    session_start: time = time(9, 15)
    first_entry: time = time(9, 20)            # never trade the first 5-min candle
    or_bars: int = 3                           # opening range = 09:15-09:30 (3 x 5-min)
    no_entries_after: time = time(14, 45)
    expiry_no_entries_after: time = time(13, 0)
    square_off: time = time(15, 15)
    max_trades_per_day: int = 3
    stop_after_losses: int = 2
    cooldown_bars: int = 2                     # 10 minutes after an exit
    max_per_strategy_per_day: int = 2         # each strategy can fire at most twice a day
    strategy_gap_bars: int = 6                 # ...and not again within 30 minutes

    # candle quality
    vol_lookback: int = 10                     # average volume of last 10 five-min candles
    vol_surge: float = 1.5
    min_body_frac: float = 0.5                 # body >= 50% of the candle range
    delta_frac: float = 0.20                   # |delta| >= 20% of candle volume, same sign as trade
    level_buffer: float = 5.0                  # futures points beyond a level to count as a break
    near_level: float = 12.0                   # "at a level" = within 12 futures points
    stop_buffer: float = 8.0                   # futures points beyond the structural stop

    # option planning
    target_delta: float = 0.55
    delta_band: Tuple[float, float] = (0.45, 0.68)
    max_spread_pct: float = 1.5
    min_sl_pct: float = 0.10
    max_sl_pct: float = 0.30
    min_rr: float = 1.5                        # need >= 1.5R of room to the next opposing level
    rr_t1: float = 2.0                         # Target 1 = 1:2
    rr_t2: float = 3.0                         # Target 2 = 1:3
    max_chase_pct: float = 0.05                # don't buy more than 5% above the signal entry price
    entry_valid_bars: int = 2                  # signal valid for 2 candles (10 min), then it expires
    theta_budget: float = 0.25                 # skip if expected decay over the hold > 25% of T1 gain
    expected_hold_min: int = 30
    time_stop_bars: int = 3                    # exit if no progress within 3 candles (15 min)

    # basis
    basis_alpha: float = 0.05                  # EMA smoothing of (futures - spot) per update
    basis_max_dev: float = 40.0                # warn if live basis differs from fair basis by > 40 pts
    risk_free: float = 0.065
    div_yield: float = 0.012


# =====================================================================================================
# Basis (futures - spot) correction
# =====================================================================================================


class Basis:
    """Live, smoothed futures-minus-spot spread and conversions between the two price worlds."""

    def __init__(self, cfg: TriggerConfig):
        self.cfg = cfg
        self.value: Optional[float] = None
        self.raw: Optional[float] = None
        self.warning: Optional[str] = None

    def update(self, spot: float, fut: float, fut_expiry: Optional[datetime] = None, now: Optional[datetime] = None):
        if not spot or not fut:
            return self.value
        self.raw = fut - spot
        a = self.cfg.basis_alpha
        self.value = self.raw if self.value is None else (1 - a) * self.value + a * self.raw
        self.warning = None
        if fut_expiry and now:
            days = max((fut_expiry - now).total_seconds() / 86400, 0)
            fair = spot * (self.cfg.risk_free - self.cfg.div_yield) * days / 365
            if abs(self.value - fair) > self.cfg.basis_max_dev:
                self.warning = (f"basis {self.value:+.0f} vs fair {fair:+.0f}: check the futures contract "
                                f"(wrong month?) or stale data")
        return self.value

    def to_fut(self, spot_level: float) -> float:
        return spot_level + (self.value or 0.0)

    def to_spot(self, fut_level: float) -> float:
        return fut_level - (self.value or 0.0)


@dataclass
class Level:
    name: str
    fut: float
    spot: float
    kind: str = "neutral"          # support / resistance / magnet / neutral

    def label(self):
        return f"{self.name} {self.fut:,.0f} (spot {self.spot:,.0f})"


# =====================================================================================================
# Inputs
# =====================================================================================================


@dataclass
class Bar:
    """One CLOSED 5-minute Nifty FUTURES candle. delta = estimated buy - sell volume (from the footprint)."""
    t: datetime
    o: float
    h: float
    l: float
    c: float
    v: float
    delta: float = 0.0
    cvd: float = 0.0               # cumulative delta at the close of this bar

    @property
    def body(self):
        return abs(self.c - self.o)

    @property
    def rng(self):
        return max(self.h - self.l, 1e-9)

    @property
    def green(self):
        return self.c > self.o


@dataclass
class OptionQuote:
    strike: int
    side: str                      # CE / PE
    ltp: float
    bid: Optional[float] = None
    ask: Optional[float] = None
    delta: Optional[float] = None
    theta: Optional[float] = None  # premium points per calendar day (negative)
    iv: Optional[float] = None
    oi: Optional[float] = None
    oi_chg_15m: Optional[float] = None

    @property
    def spread_pct(self):
        if not self.bid or not self.ask:
            return None
        mid = (self.bid + self.ask) / 2
        return (self.ask - self.bid) / mid * 100 if mid else None


@dataclass
class ChainContext:
    """Option-chain context in SPOT terms (strikes)."""
    spot: float
    call_wall: Optional[int] = None            # strike with the largest call OI
    put_wall: Optional[int] = None             # strike with the largest put OI
    max_pain: Optional[int] = None
    pcr: Optional[float] = None
    pcr_chg_15m: Optional[float] = None        # change in PCR over the last 15 min
    oi_shift_15m: Optional[float] = None       # (put dOI - call dOI) near ATM over the last 15 min; + = bullish
    is_expiry: bool = False
    quotes: Dict[Tuple[int, str], OptionQuote] = field(default_factory=dict)


@dataclass
class Snapshot:
    """Everything the engine needs at one moment."""
    now: datetime
    fut: float
    spot: float
    bars: List[Bar]                            # closed 5-min futures candles, today, oldest first
    vwap: Optional[float] = None               # futures VWAP
    poc: Optional[float] = None                # session POC (futures)
    vah: Optional[float] = None                # session value area high (futures)
    val: Optional[float] = None                # session value area low (futures)
    prev_high: Optional[float] = None          # previous day, FUTURES terms (same contract) if available
    prev_low: Optional[float] = None
    prev_close: Optional[float] = None
    prev_vah: Optional[float] = None
    prev_val: Optional[float] = None
    fut_expiry: Optional[datetime] = None      # futures contract expiry (for the fair-basis check)
    chain: Optional[ChainContext] = None


# =====================================================================================================
# Outputs
# =====================================================================================================


@dataclass
class Signal:
    id: str
    strategy: str
    direction: str                 # LONG (buy CE) / SHORT (buy PE)
    created: datetime
    fut_entry: float
    fut_stop: float
    fut_t1: float
    fut_t2: float
    spot_entry: float
    spot_stop: float
    spot_t1: float
    basis: float
    score: int
    reasons: List[str]
    warnings: List[str] = field(default_factory=list)
    # option plan
    option: Optional[str] = None
    strike: Optional[int] = None
    side: Optional[str] = None
    opt_entry: Optional[float] = None
    opt_sl: Optional[float] = None
    opt_t1: Optional[float] = None
    opt_t2: Optional[float] = None
    opt_delta: Optional[float] = None
    decay_hold: Optional[float] = None
    max_entry: Optional[float] = None    # don't chase above this premium
    valid_until: Optional[datetime] = None
    # lifecycle
    status: str = "TRIGGERED"      # TRIGGERED -> ACTIVE -> T1_HIT -> EXITED ; or SKIPPED
    trail: Optional[float] = None  # current trailing stop (futures)
    bars_held: int = 0
    best_fut: Optional[float] = None
    exit_time: Optional[datetime] = None
    exit_fut: Optional[float] = None
    exit_reason: Optional[str] = None
    result_points: Optional[float] = None   # futures points in the trade direction
    est_opt_exit: Optional[float] = None

    def to_json(self):
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, datetime):
                d[k] = v.isoformat()
        return d


# =====================================================================================================
# Helpers
# =====================================================================================================


def _avg_vol(bars: List[Bar], n: int) -> float:
    prev = bars[-n - 1:-1]
    return sum(b.v for b in prev) / len(prev) if prev else 0.0


def _delta_ok(bar: Bar, direction: str, frac: float) -> bool:
    if not bar.v:
        return False
    share = bar.delta / bar.v
    return share >= frac if direction == "LONG" else share <= -frac


def _cvd_slope(bars: List[Bar], n=3) -> float:
    if len(bars) < n + 1:
        return 0.0
    return bars[-1].cvd - bars[-1 - n].cvd


def _strong_close(bar: Bar, direction: str, cfg: TriggerConfig) -> bool:
    if bar.body < cfg.min_body_frac * bar.rng:
        return False
    return bar.green if direction == "LONG" else (not bar.green)


def _atr(bars: List[Bar], n=10) -> float:
    xs = bars[-n:]
    return sum(b.rng for b in xs) / len(xs) if xs else 0.0


def _sgn(direction: str) -> int:
    return 1 if direction == "LONG" else -1


# =====================================================================================================
# The 10 strategies. Each looks at the LAST CLOSED bar and returns a draft or None.
# Draft = (direction, fut_stop, fut_t1, reasons). Entry = last close (futures).
# =====================================================================================================

Draft = Tuple[str, float, float, List[str]]


class Strategies:
    def __init__(self, cfg: TriggerConfig):
        self.cfg = cfg

    # ---- shared level map (futures terms) ----
    def levels(self, s: Snapshot, basis: Basis) -> List[Level]:
        L = []
        def add(name, fut, kind):
            if fut is not None:
                L.append(Level(name, fut, basis.to_spot(fut), kind))
        add("VWAP", s.vwap, "magnet"); add("POC", s.poc, "magnet")
        add("VAH", s.vah, "resistance"); add("VAL", s.val, "support")
        add("Prev high", s.prev_high, "resistance"); add("Prev low", s.prev_low, "support")
        add("Prev VAH", s.prev_vah, "resistance"); add("Prev VAL", s.prev_val, "support")
        or_h, or_l = self.opening_range(s)
        add("OR high", or_h, "resistance"); add("OR low", or_l, "support")
        c = s.chain
        if c:
            if c.call_wall:
                L.append(Level(f"Call wall {c.call_wall}", basis.to_fut(c.call_wall), c.call_wall, "resistance"))
            if c.put_wall:
                L.append(Level(f"Put wall {c.put_wall}", basis.to_fut(c.put_wall), c.put_wall, "support"))
            if c.max_pain:
                L.append(Level(f"Max pain {c.max_pain}", basis.to_fut(c.max_pain), c.max_pain, "magnet"))
        return L

    def opening_range(self, s: Snapshot):
        orb = [b for b in s.bars if b.t.time() < (datetime.combine(b.t.date(), self.cfg.session_start)
                                                  + timedelta(minutes=self.cfg.or_bars * self.cfg.bar_minutes)).time()]
        if len(orb) < self.cfg.or_bars:
            return None, None
        return max(b.h for b in orb), min(b.l for b in orb)

    def _next_level(self, price, direction, levels: List[Level], min_dist=15.0):
        """Nearest level beyond price in the trade direction (futures)."""
        cands = [l for l in levels if (l.fut - price) * _sgn(direction) > min_dist]
        return min(cands, key=lambda l: abs(l.fut - price)) if cands else None

    def _target(self, entry, stop, direction, levels):
        """T1 = the nearest level beyond entry that still pays >= min_rr x risk; closer levels are listed
        as obstacles (price may stall there). No such level -> 2R."""
        risk = abs(entry - stop)
        beyond = sorted([l for l in levels if (l.fut - entry) * _sgn(direction) > 15.0],
                        key=lambda l: abs(l.fut - entry))
        need = self.cfg.min_rr * risk
        for i, l in enumerate(beyond):
            if abs(l.fut - entry) >= need:
                obstacles = [o.label() for o in beyond[:i]]
                txt = l.label() + (f"; in the way: {', '.join(obstacles[:3])}" if obstacles else "")
                return l.fut, txt
        obstacles = [o.label() for o in beyond[:3]]
        return entry + _sgn(direction) * 2 * risk, "2R" + (f"; in the way: {', '.join(obstacles)}" if obstacles else "")

    # 1 ------------------------------------------------------------------------------------------
    def s1_orb_breakout(self, s, basis, L) -> Optional[Draft]:
        """Opening Range Breakout (09:30-11:00): strong 5-min close beyond the 09:15-09:30 range with
        volume, delta and VWAP agreeing."""
        cfg, b = self.cfg, s.bars[-1]
        if not (time(9, 30) <= b.t.time() <= time(11, 0)):
            return None
        hi, lo = self.opening_range(s)
        if hi is None:
            return None
        for d, lvl in (("LONG", hi), ("SHORT", lo)):
            broke = (b.c > lvl + cfg.level_buffer) if d == "LONG" else (b.c < lvl - cfg.level_buffer)
            prev_inside = lo <= s.bars[-2].c <= hi if len(s.bars) >= 2 else True
            if broke and prev_inside and _strong_close(b, d, cfg) and b.v >= cfg.vol_surge * _avg_vol(s.bars, cfg.vol_lookback) \
                    and _delta_ok(b, d, cfg.delta_frac) and s.vwap and (b.c - s.vwap) * _sgn(d) > 0:
                stop = (b.l if d == "LONG" else b.h) - _sgn(d) * cfg.stop_buffer
                t1, tl = self._target(b.c, stop, d, L)
                return d, stop, t1, [f"5-min close {b.c:,.0f} broke OR {'high' if d == 'LONG' else 'low'} {lvl:,.0f}",
                                     "volume surge, delta and VWAP agree", f"target {tl}"]
        return None

    # 2 ------------------------------------------------------------------------------------------
    def s2_orb_retest(self, s, basis, L) -> Optional[Draft]:
        """Breakout then retest: price broke the OR within the last 6 candles, came back to the broken edge,
        and this candle held it and closed away with delta."""
        cfg, b = self.cfg, s.bars[-1]
        if not (time(9, 40) <= b.t.time() <= time(12, 0)):
            return None
        hi, lo = self.opening_range(s)
        if hi is None or len(s.bars) < 6:
            return None
        recent = s.bars[-7:-1]
        for d, lvl in (("LONG", hi), ("SHORT", lo)):
            broke_before = any((x.c > lvl + cfg.level_buffer) if d == "LONG" else (x.c < lvl - cfg.level_buffer) for x in recent)
            touched = (b.l <= lvl + cfg.near_level) if d == "LONG" else (b.h >= lvl - cfg.near_level)
            held = (b.c > lvl) if d == "LONG" else (b.c < lvl)
            if broke_before and touched and held and _strong_close(b, d, cfg) and _delta_ok(b, d, cfg.delta_frac / 2):
                stop = lvl - _sgn(d) * (cfg.stop_buffer + 5)
                t1, tl = self._target(b.c, stop, d, L)
                return d, stop, t1, [f"retest of broken OR {'high' if d == 'LONG' else 'low'} {lvl:,.0f} held",
                                     "closed away with delta", f"target {tl}"]
        return None

    # 3 ------------------------------------------------------------------------------------------
    def s3_failed_breakout(self, s, basis, L) -> Optional[Draft]:
        """Failed breakout / rejection (1 Dec 12:20 example): previous candle poked beyond a resistance
        (VAH, OR high, prev high, CALL WALL converted to futures); this candle closes back inside with
        opposite delta -> trade the reversal (and the mirror at support)."""
        cfg = self.cfg
        if len(s.bars) < 3:
            return None
        b, p = s.bars[-1], s.bars[-2]
        for lvl in L:
            if lvl.kind == "resistance":
                poked = max(p.h, b.h) > lvl.fut + cfg.level_buffer
                back = b.c < lvl.fut and (b.c < b.o)
                if poked and back and _delta_ok(b, "SHORT", cfg.delta_frac / 2) and b.body >= 0.4 * b.rng:
                    stop = max(p.h, b.h) + cfg.stop_buffer
                    t1, tl = self._target(b.c, stop, "SHORT", L)
                    return "SHORT", stop, t1, [f"failed breakout above {lvl.label()}: closed back below",
                                               "sell delta on the rejection candle", f"target {tl}"]
            if lvl.kind == "support":
                poked = min(p.l, b.l) < lvl.fut - cfg.level_buffer
                back = b.c > lvl.fut and b.c > b.o
                if poked and back and _delta_ok(b, "LONG", cfg.delta_frac / 2) and b.body >= 0.4 * b.rng:
                    stop = min(p.l, b.l) - cfg.stop_buffer
                    t1, tl = self._target(b.c, stop, "LONG", L)
                    return "LONG", stop, t1, [f"failed breakdown below {lvl.label()}: closed back above",
                                              "buy delta on the reclaim candle", f"target {tl}"]
        return None

    # 4 ------------------------------------------------------------------------------------------
    def s4_vwap_pullback(self, s, basis, L) -> Optional[Draft]:
        """Trend continuation: 6 of the last 8 closes on one side of VWAP and CVD trending the same way;
        price pulls back to VWAP (within near_level) and closes back in the trend direction."""
        cfg = self.cfg
        if not s.vwap or len(s.bars) < 9:
            return None
        b = s.bars[-1]
        last8 = s.bars[-9:-1]
        for d in ("LONG", "SHORT"):
            side = sum(1 for x in last8 if (x.c - s.vwap) * _sgn(d) > 0)
            cvd_trend = (s.bars[-1].cvd - s.bars[-9].cvd) * _sgn(d) > 0
            tagged = abs((b.l if d == "LONG" else b.h) - s.vwap) <= cfg.near_level
            if side >= 6 and cvd_trend and tagged and (b.c - s.vwap) * _sgn(d) > 0 and _strong_close(b, d, cfg):
                stop = s.vwap - _sgn(d) * (cfg.stop_buffer + 7)
                t1, tl = self._target(b.c, stop, d, L)
                return d, stop, t1, ["trend day: price held one side of VWAP, CVD trending",
                                     f"pullback to VWAP {s.vwap:,.0f} held", f"target {tl}"]
        return None

    # 5 ------------------------------------------------------------------------------------------
    def s5_vwap_reclaim(self, s, basis, L) -> Optional[Draft]:
        """Trend change: after 4+ closes on one side of VWAP, two consecutive closes on the other side
        with delta, and CVD turning -> trade the new side."""
        cfg = self.cfg
        if not s.vwap or len(s.bars) < 7:
            return None
        b, p = s.bars[-1], s.bars[-2]
        before = s.bars[-7:-2]
        for d in ("LONG", "SHORT"):
            was_other = sum(1 for x in before if (x.c - s.vwap) * _sgn(d) < 0) >= 4
            two_closes = (b.c - s.vwap) * _sgn(d) > cfg.level_buffer and (p.c - s.vwap) * _sgn(d) > 0
            if was_other and two_closes and _delta_ok(b, d, cfg.delta_frac / 2) and _cvd_slope(s.bars, 3) * _sgn(d) > 0:
                stop = min(b.l, p.l) - cfg.stop_buffer if d == "LONG" else max(b.h, p.h) + cfg.stop_buffer
                t1, tl = self._target(b.c, stop, d, L)
                return d, stop, t1, [f"VWAP {'reclaimed' if d == 'LONG' else 'lost'} for 2 candles",
                                     "CVD turning with it", f"target {tl}"]
        return None

    # 6 ------------------------------------------------------------------------------------------
    def s6_value_area_return(self, s, basis, L) -> Optional[Draft]:
        """80% rule: market opened outside the PREVIOUS day's value area, then 2 consecutive 5-min closes
        back inside -> target the opposite edge of the previous value area."""
        cfg = self.cfg
        if s.prev_vah is None or s.prev_val is None or len(s.bars) < 4:
            return None
        b, p, first = s.bars[-1], s.bars[-2], s.bars[0]
        inside = lambda x: s.prev_val < x.c < s.prev_vah
        if not (inside(b) and inside(p)) or inside(s.bars[-3]):
            return None
        if first.o > s.prev_vah:
            stop = max(b.h, p.h) + cfg.stop_buffer
            return "SHORT", stop, s.prev_val, [f"opened above previous value area, re-entered below prev VAH {s.prev_vah:,.0f}",
                                               f"target prev VAL {s.prev_val:,.0f}"]
        if first.o < s.prev_val:
            stop = min(b.l, p.l) - cfg.stop_buffer
            return "LONG", stop, s.prev_vah, [f"opened below previous value area, re-entered above prev VAL {s.prev_val:,.0f}",
                                              f"target prev VAH {s.prev_vah:,.0f}"]
        return None

    # 7 ------------------------------------------------------------------------------------------
    def s7_wall_break(self, s, basis, L) -> Optional[Draft]:
        """OI wall break (writer squeeze): 5-min close beyond the CALL wall (converted to futures) while
        call OI at that strike is FALLING over 15 min (writers covering) -> buy CE. Mirror for the put wall."""
        cfg, c = self.cfg, s.chain
        if not c or len(s.bars) < 2:
            return None
        b = s.bars[-1]
        if c.call_wall:
            w = basis.to_fut(c.call_wall)
            q = c.quotes.get((c.call_wall, "CE"))
            covering = q is not None and q.oi_chg_15m is not None and q.oi_chg_15m < 0
            if b.c > w + cfg.level_buffer and s.bars[-2].c <= w and covering and _strong_close(b, "LONG", cfg) \
                    and _delta_ok(b, "LONG", cfg.delta_frac):
                stop = w - cfg.stop_buffer - 10
                t1, tl = self._target(b.c, stop, "LONG", L)
                return "LONG", stop, t1, [f"broke call wall {c.call_wall} (futures {w:,.0f})",
                                          "call writers covering (OI falling 15 min)", f"target {tl}"]
        if c.put_wall:
            w = basis.to_fut(c.put_wall)
            q = c.quotes.get((c.put_wall, "PE"))
            covering = q is not None and q.oi_chg_15m is not None and q.oi_chg_15m < 0
            if b.c < w - cfg.level_buffer and s.bars[-2].c >= w and covering and _strong_close(b, "SHORT", cfg) \
                    and _delta_ok(b, "SHORT", cfg.delta_frac):
                stop = w + cfg.stop_buffer + 10
                t1, tl = self._target(b.c, stop, "SHORT", L)
                return "SHORT", stop, t1, [f"broke put wall {c.put_wall} (futures {w:,.0f})",
                                           "put writers covering (OI falling 15 min)", f"target {tl}"]
        return None

    # 8 ------------------------------------------------------------------------------------------
    def s8_cvd_divergence(self, s, basis, L) -> Optional[Draft]:
        """At a support (resistance) level, price makes a new 8-candle low (high) but CVD does not;
        the candle closes in its upper (lower) half -> reversal."""
        cfg = self.cfg
        if len(s.bars) < 9:
            return None
        b, prev = s.bars[-1], s.bars[-9:-1]
        for lvl in L:
            if lvl.kind == "support" and abs(b.l - lvl.fut) <= cfg.near_level:
                if b.l < min(x.l for x in prev) and b.cvd > min(x.cvd for x in prev) and (b.c - b.l) / b.rng >= 0.5:
                    stop = b.l - cfg.stop_buffer
                    t1, tl = self._target(b.c, stop, "LONG", L)
                    return "LONG", stop, t1, [f"new low at {lvl.label()} but CVD higher (bullish divergence)",
                                              f"target {tl}"]
            if lvl.kind == "resistance" and abs(b.h - lvl.fut) <= cfg.near_level:
                if b.h > max(x.h for x in prev) and b.cvd < max(x.cvd for x in prev) and (b.h - b.c) / b.rng >= 0.5:
                    stop = b.h + cfg.stop_buffer
                    t1, tl = self._target(b.c, stop, "SHORT", L)
                    return "SHORT", stop, t1, [f"new high at {lvl.label()} but CVD lower (bearish divergence)",
                                               f"target {tl}"]
        return None

    # 9 ------------------------------------------------------------------------------------------
    def s9_absorption(self, s, basis, L) -> Optional[Draft]:
        """Absorption at a level: heavy SELL delta (<= -30% of volume) at support but the candle closes in
        its upper half and above the open-low midpoint -> passive buyers absorbed sellers -> CE (mirror)."""
        cfg = self.cfg
        if len(s.bars) < 3:
            return None
        b = s.bars[-1]
        if not b.v or b.v < _avg_vol(s.bars, cfg.vol_lookback):
            return None
        share = b.delta / b.v
        for lvl in L:
            if lvl.kind in ("support", "magnet") and abs(b.l - lvl.fut) <= cfg.near_level:
                if share <= -0.30 and (b.c - b.l) / b.rng >= 0.6:
                    stop = b.l - cfg.stop_buffer
                    t1, tl = self._target(b.c, stop, "LONG", L)
                    return "LONG", stop, t1, [f"sellers absorbed at {lvl.label()} (delta {share:.0%}, closed high)",
                                              f"target {tl}"]
            if lvl.kind in ("resistance", "magnet") and abs(b.h - lvl.fut) <= cfg.near_level:
                if share >= 0.30 and (b.h - b.c) / b.rng >= 0.6:
                    stop = b.h + cfg.stop_buffer
                    t1, tl = self._target(b.c, stop, "SHORT", L)
                    return "SHORT", stop, t1, [f"buyers absorbed at {lvl.label()} (delta {share:+.0%}, closed low)",
                                               f"target {tl}"]
        return None

    # 10 -----------------------------------------------------------------------------------------
    def s10_squeeze_breakout(self, s, basis, L) -> Optional[Draft]:
        """Compression breakout: 4+ narrow candles (range < 60% of the 10-bar ATR) in a tight box, then a
        strong close out of the box with volume surge and delta."""
        cfg = self.cfg
        if len(s.bars) < 14:
            return None
        b = s.bars[-1]
        box = s.bars[-5:-1]
        atr = _atr(s.bars[-15:-5], 10)
        if not atr or any(x.rng > 0.6 * atr for x in box):
            return None
        hi, lo = max(x.h for x in box), min(x.l for x in box)
        for d in ("LONG", "SHORT"):
            broke = (b.c > hi + 2) if d == "LONG" else (b.c < lo - 2)
            if broke and _strong_close(b, d, cfg) and b.v >= cfg.vol_surge * _avg_vol(s.bars, cfg.vol_lookback) \
                    and _delta_ok(b, d, cfg.delta_frac):
                stop = (lo if d == "LONG" else hi) - _sgn(d) * cfg.stop_buffer
                t1, tl = self._target(b.c, stop, d, L)
                return d, stop, t1, [f"breakout of a {len(box)}-candle squeeze ({lo:,.0f}-{hi:,.0f})",
                                     "volume surge and delta", f"target {tl}"]
        return None

    def all(self) -> List[Tuple[str, Callable]]:
        return [("S1 ORB breakout", self.s1_orb_breakout), ("S2 ORB retest", self.s2_orb_retest),
                ("S3 Failed breakout", self.s3_failed_breakout), ("S4 VWAP pullback", self.s4_vwap_pullback),
                ("S5 VWAP reclaim/loss", self.s5_vwap_reclaim), ("S6 Value-area return", self.s6_value_area_return),
                ("S7 OI wall break", self.s7_wall_break), ("S8 CVD divergence", self.s8_cvd_divergence),
                ("S9 Absorption", self.s9_absorption), ("S10 Squeeze breakout", self.s10_squeeze_breakout)]


# =====================================================================================================
# Engine: filters, scoring, option plan, trade management, journal
# =====================================================================================================


class TriggerEngine:
    def __init__(self, cfg: Optional[TriggerConfig] = None, journal_path: Optional[str] = "data/trade_triggers.jsonl",
                 on_signal: Optional[Callable[[str, Signal], None]] = None):
        self.cfg = cfg or TriggerConfig()
        self.basis = Basis(self.cfg)
        self.strats = Strategies(self.cfg)
        self.journal_path = journal_path
        self.on_signal = on_signal                  # callback(event, signal) e.g. to send an alert
        self.signals: List[Signal] = []
        self.active: Optional[Signal] = None
        self.losses = 0
        self.last_exit_bar: Optional[int] = None
        self.fired_today: Dict[str, int] = {}
        self.last_fire_bar: Dict[str, int] = {}
        self.day = None
        self.last_bar_time = None

    # ---------------- daily reset ----------------
    def _maybe_reset(self, now: datetime):
        if self.day != now.date():
            self.day = now.date()
            self.signals, self.active, self.losses = [], None, 0
            self.last_exit_bar, self.fired_today, self.last_bar_time = None, {}, None
            self.last_fire_bar = {}

    # ---------------- public API ----------------
    def on_snapshot(self, s: Snapshot) -> List[Signal]:
        """Call on EVERY poll (~2 s). Updates basis and manages the open trade; evaluates the strategies
        only when a new 5-min bar has closed. Returns signals created by this call."""
        self._maybe_reset(s.now)
        self.basis.update(s.spot, s.fut, s.fut_expiry, s.now)
        new = []
        if self.active:
            self._manage_tick(s)
        if s.bars and s.bars[-1].t != self.last_bar_time:
            self.last_bar_time = s.bars[-1].t
            if self.active:
                self._manage_bar(s)
            new = self._evaluate(s)
        return new

    def levels_table(self, s: Snapshot) -> List[dict]:
        """For the UI: every level in futures AND spot terms, nearest first."""
        L = self.strats.levels(s, self.basis)
        return [{"level": l.name, "futures": round(l.fut, 1), "spot": round(l.spot, 1), "kind": l.kind,
                 "distance_pts": round(l.fut - s.fut, 1)} for l in sorted(L, key=lambda l: abs(l.fut - s.fut))]

    # ---------------- evaluation ----------------
    def _can_enter(self, s: Snapshot) -> Optional[str]:
        cfg, t = self.cfg, s.bars[-1].t.time() if s.bars else s.now.time()
        cut = cfg.expiry_no_entries_after if (s.chain and s.chain.is_expiry) else cfg.no_entries_after
        if t < cfg.first_entry:
            return "first candle"
        if t >= cut:
            return f"after {cut.strftime('%H:%M')} cut-off"
        if self.active:
            return "trade already open"
        taken = [x for x in self.signals if x.status != "SKIPPED"]
        if len(taken) >= cfg.max_trades_per_day:
            return "max trades reached"
        if self.losses >= cfg.stop_after_losses:
            return "loss limit reached"
        if self.last_exit_bar is not None and len(s.bars) - self.last_exit_bar < cfg.cooldown_bars:
            return "cooldown"
        return None

    def _evaluate(self, s: Snapshot) -> List[Signal]:
        if len(s.bars) < 2 or self.basis.value is None:
            return []
        block = self._can_enter(s)
        L = self.strats.levels(s, self.basis)
        created = []
        for name, fn in self.strats.all():
            if self.fired_today.get(name, 0) >= self.cfg.max_per_strategy_per_day:
                continue
            if name in self.last_fire_bar and len(s.bars) - self.last_fire_bar[name] < self.cfg.strategy_gap_bars:
                continue
            try:
                draft = fn(s, self.basis, L)
            except Exception as e:                     # a buggy rule must never stop the desk
                draft = None
                print(f"[triggers] {name} error: {e}")
            if not draft:
                continue
            # confluence: another strategy agreeing with a signal made on THIS candle -> merge, don't duplicate
            same = [x for x in created if x.direction == draft[0]]
            if same:
                same[0].reasons.append(f"confluence: {name} agrees ({draft[3][0]})")
                same[0].score = min(100, same[0].score + 5)
                self.fired_today[name] = self.fired_today.get(name, 0) + 1
                self.last_fire_bar[name] = len(s.bars)
                continue
            sig = self._build(name, draft, s)
            if sig is None:
                continue
            if block:
                sig.status, sig.exit_reason = "SKIPPED", block
            self.fired_today[name] = self.fired_today.get(name, 0) + 1
            self.last_fire_bar[name] = len(s.bars)
            self.signals.append(sig)
            created.append(sig)
            self._log("SIGNAL", sig)
            if sig.status != "SKIPPED":
                self.active = sig
                sig.status = "ACTIVE"
                block = "trade already open"           # only one live trade at a time
        return created

    def _score(self, d: str, s: Snapshot, b: Bar) -> Tuple[int, List[str]]:
        """0-100 confidence from independent confirmations."""
        pts, why = 40, []
        if s.vwap and (b.c - s.vwap) * _sgn(d) > 0:
            pts += 10; why.append("VWAP side agrees")
        if _delta_ok(b, d, self.cfg.delta_frac):
            pts += 10; why.append("strong delta")
        if _cvd_slope(s.bars, 3) * _sgn(d) > 0:
            pts += 10; why.append("CVD slope agrees")
        if b.v >= self.cfg.vol_surge * _avg_vol(s.bars, self.cfg.vol_lookback):
            pts += 10; why.append("volume surge")
        c = s.chain
        if c and c.oi_shift_15m is not None and c.oi_shift_15m * _sgn(d) > 0:
            pts += 10; why.append("OI shift (15 min) agrees")
        if c and c.pcr_chg_15m is not None and c.pcr_chg_15m * _sgn(d) > 0:
            pts += 5; why.append("PCR rising/falling with trade")
        if c and c.is_expiry:
            pts -= 15; why.append("expiry day (-15)")
        return max(0, min(100, pts)), why

    def _build(self, name: str, draft: Draft, s: Snapshot) -> Optional[Signal]:
        cfg = self.cfg
        d, stop, t1, reasons = draft
        b = s.bars[-1]
        entry = b.c
        risk = abs(entry - stop)
        if risk <= 0:
            return None
        if (t1 - entry) * _sgn(d) < cfg.min_rr * risk:          # not enough room to the next level
            return None
        room = abs(t1 - entry)                                   # distance to the next opposing level
        t1 = entry + _sgn(d) * cfg.rr_t1 * risk                  # Target 1 = 1:2
        t2 = entry + _sgn(d) * cfg.rr_t2 * risk                  # Target 2 = 1:3
        if room < cfg.rr_t1 * risk:
            reasons = reasons + [f"note: a level sits {room:.0f} pts away, before Target 1 ({cfg.rr_t1 * risk:.0f} pts)"]
        score, why = self._score(d, s, b)
        bs = self.basis.value
        closed_at = b.t + timedelta(minutes=cfg.bar_minutes)    # signal time = candle CLOSE
        sig = Signal(id=f"{closed_at:%Y%m%d-%H%M}-{name.split()[0]}", strategy=name, direction=d, created=closed_at,
                     fut_entry=round(entry, 1), fut_stop=round(stop, 1), fut_t1=round(t1, 1), fut_t2=round(t2, 1),
                     spot_entry=round(entry - bs, 1), spot_stop=round(stop - bs, 1), spot_t1=round(t1 - bs, 1),
                     basis=round(bs, 1), score=score, reasons=reasons + why, trail=round(stop, 1), best_fut=entry)
        if self.basis.warning:
            sig.warnings.append(self.basis.warning)
        ok = self._plan_option(sig, s)
        if not ok:
            sig.status, sig.exit_reason = "SKIPPED", sig.exit_reason or "no suitable option"
        return sig

    def _plan_option(self, sig: Signal, s: Snapshot) -> bool:
        """Choose the strike by delta from the SPOT chain; translate the futures stop/targets into premium.
        Points moved are the same for spot and futures, so premium move ~= |delta| x points."""
        cfg, c = self.cfg, s.chain
        if not c or not c.quotes:
            sig.warnings.append("no option chain: futures plan only")
            return True
        side = "CE" if sig.direction == "LONG" else "PE"
        best = None
        for (k, sd), q in c.quotes.items():
            if sd != side or q.delta is None or not q.ltp:
                continue
            ad = abs(q.delta)
            if not (cfg.delta_band[0] <= ad <= cfg.delta_band[1]):
                continue
            if q.spread_pct is not None and q.spread_pct > cfg.max_spread_pct:
                continue
            if q.iv is not None and q.iv <= 0:          # Upstox returns 0 IV for some ITM strikes on expiry
                continue
            sc = abs(ad - cfg.target_delta)
            if best is None or sc < best[0]:
                best = (sc, k, q)
        if not best:
            sig.exit_reason = "no strike with delta 0.45-0.68 and a tight spread"
            return False
        _, k, q = best
        ad = abs(q.delta)
        entry = q.ask or q.ltp
        risk_pts = abs(sig.fut_entry - sig.fut_stop)
        sl = entry - ad * risk_pts
        sl = min(sl, entry * (1 - cfg.min_sl_pct))
        sl = max(sl, entry * (1 - cfg.max_sl_pct))
        prem_risk = entry - sl
        t1 = entry + cfg.rr_t1 * prem_risk                       # 1:2 on the premium
        t2 = entry + cfg.rr_t2 * prem_risk                       # 1:3 on the premium
        # theta budget over the expected hold
        minutes_left = max((datetime.combine(s.now.date(), time(15, 30)) - s.now).total_seconds() / 60, 1)
        hold = min(cfg.expected_hold_min, minutes_left)
        if c.is_expiry:
            intrinsic = max(0.0, (s.spot - k) if side == "CE" else (k - s.spot))
            time_value = max(q.ltp - intrinsic, 0.0)
            decay = time_value * hold / minutes_left          # expiry: time value melts toward 15:30
        else:
            decay = abs(q.theta or 0.0) * hold / (24 * 60)    # theta is per calendar day
        sig.decay_hold = round(decay, 2)
        if (t1 - entry) > 0 and decay > cfg.theta_budget * (t1 - entry):
            sig.exit_reason = f"time decay {decay:.1f} over {hold:.0f} min > {cfg.theta_budget:.0%} of the T1 gain"
            sig.option, sig.strike, sig.side = f"NIFTY {k} {side}", k, side
            return False
        if abs(ad * risk_pts - prem_risk) > 0.5:
            sig.warnings.append(f"premium stop clamped to {cfg.min_sl_pct:.0%}-{cfg.max_sl_pct:.0%} of premium")
        sig.option, sig.strike, sig.side, sig.opt_delta = f"NIFTY {k} {side}", k, side, round(q.delta, 2)
        sig.opt_entry, sig.opt_sl, sig.opt_t1, sig.opt_t2 = round(entry, 2), round(sl, 2), round(t1, 2), round(t2, 2)
        # keep futures/spot levels consistent with the PREMIUM plan (premium move = |delta| x points)
        dsg = _sgn(sig.direction)
        sig.fut_stop = round(sig.fut_entry - dsg * prem_risk / ad, 1)
        sig.fut_t1 = round(sig.fut_entry + dsg * (t1 - entry) / ad, 1)
        sig.fut_t2 = round(sig.fut_entry + dsg * (t2 - entry) / ad, 1)
        sig.spot_stop, sig.spot_t1 = round(sig.fut_stop - sig.basis, 1), round(sig.fut_t1 - sig.basis, 1)
        sig.trail = sig.fut_stop
        sig.max_entry = round(entry * (1 + cfg.max_chase_pct), 2)
        sig.valid_until = sig.created + timedelta(minutes=cfg.entry_valid_bars * cfg.bar_minutes)
        return True

    # ---------------- display ----------------
    def premium_now(self, sig: Signal, fut_now: float) -> Optional[float]:
        """Estimated option premium from the futures move since entry (delta approximation)."""
        if not sig.opt_entry or sig.opt_delta is None:
            return None
        return round(sig.opt_entry + abs(sig.opt_delta) * (fut_now - sig.fut_entry) * _sgn(sig.direction), 2)

    def trade_card(self, sig: Signal) -> str:
        """Plain-text trade card: what to buy, at what price, stop, targets, trail - futures AND spot."""
        side_word = "CALL (CE)" if sig.direction == "LONG" else "PUT (PE)"
        L = [f"{sig.created:%H:%M}  {sig.strategy}  ->  BUY {side_word}   score {sig.score}/100   [{sig.status}]"]
        if sig.option and sig.opt_entry:
            r = sig.opt_entry - sig.opt_sl
            L += [f"  Option   : {sig.option}  (delta {sig.opt_delta:+.2f})",
                  f"  Entry    : Rs {sig.opt_entry:,.2f}   (limit order; do not pay more than Rs {sig.max_entry:,.2f};"
                  f" valid until {sig.valid_until:%H:%M})",
                  f"  Stop loss: Rs {sig.opt_sl:,.2f}   (risk Rs {r:,.2f} = {r / sig.opt_entry:.0%})",
                  f"  Target 1 : Rs {sig.opt_t1:,.2f}   (1:{self.cfg.rr_t1:g})  -> move stop to entry Rs {sig.opt_entry:,.2f}",
                  f"  Target 2 : Rs {sig.opt_t2:,.2f}   (1:{self.cfg.rr_t2:g})  -> exit, or keep trailing",
                  f"  Trail    : after Target 1, stop under each completed 5-min candle; time stop if no move in "
                  f"{self.cfg.time_stop_bars * self.cfg.bar_minutes} min"]
        elif sig.option:
            L.append(f"  Option   : {sig.option} -> not tradable: {sig.exit_reason}")
        else:
            L.append("  Option   : (no chain) trade levels below are for the underlying")
        L += [f"  Nifty levels (futures | spot, basis {sig.basis:+.0f}):",
              f"     entry {sig.fut_entry:,.0f} | {sig.spot_entry:,.0f}    stop {sig.fut_stop:,.0f} | {sig.spot_stop:,.0f}"
              f"    T1 {sig.fut_t1:,.0f} | {sig.fut_t1 - sig.basis:,.0f}    T2 {sig.fut_t2:,.0f} | {sig.fut_t2 - sig.basis:,.0f}",
              "  Why      : " + "; ".join(sig.reasons[:4])]
        if sig.warnings:
            L.append("  Warnings : " + "; ".join(sig.warnings))
        if sig.status == "EXITED":
            L.append(f"  Result   : {sig.exit_reason} at fut {sig.exit_fut:,.0f}: {sig.result_points:+.0f} pts"
                     + (f", est. premium Rs {sig.est_opt_exit:,.2f}" if sig.est_opt_exit else ""))
        return "\n".join(L)

    # ---------------- trade management ----------------
    def _manage_tick(self, s: Snapshot):
        g = self.active
        d = _sgn(g.direction)
        px = s.fut
        g.best_fut = px if g.best_fut is None else (max(g.best_fut, px) if d > 0 else min(g.best_fut, px))
        if (px - g.trail) * d <= 0:
            self._exit(g, s, px, "STOP" if g.status == "ACTIVE" else "TRAIL STOP")
        elif (px - g.fut_t2) * d >= 0:
            self._exit(g, s, px, "TARGET 2")
        elif g.status == "ACTIVE" and (px - g.fut_t1) * d >= 0:
            g.status = "T1_HIT"
            g.trail = g.fut_entry                      # stop to breakeven at T1
            self._log("T1_HIT", g)
        elif s.now.time() >= self.cfg.square_off:
            self._exit(g, s, px, "SQUARE-OFF 15:15")

    def _manage_bar(self, s: Snapshot):
        g = self.active
        if not g:
            return
        g.bars_held += 1
        d = _sgn(g.direction)
        b = s.bars[-1]
        if g.status == "T1_HIT":                        # trail under each completed 5-min candle
            new = (b.l - self.cfg.stop_buffer / 2) if d > 0 else (b.h + self.cfg.stop_buffer / 2)
            if (new - g.trail) * d > 0:
                g.trail = round(new, 1)
                self._log("TRAIL", g)
        risk = abs(g.fut_entry - g.fut_stop)
        progress = (g.best_fut - g.fut_entry) * d
        if g.status == "ACTIVE" and g.bars_held >= self.cfg.time_stop_bars and progress < 0.5 * risk:
            self._exit(g, s, b.c, "TIME STOP (no progress in 15 min)")

    def _exit(self, g: Signal, s: Snapshot, px: float, reason: str):
        d = _sgn(g.direction)
        g.status, g.exit_time, g.exit_fut, g.exit_reason = "EXITED", s.now, round(px, 1), reason
        g.result_points = round((px - g.fut_entry) * d, 1)
        if g.opt_entry and g.opt_delta:
            g.est_opt_exit = round(g.opt_entry + abs(g.opt_delta) * g.result_points - (g.decay_hold or 0) *
                                   min(g.bars_held * self.cfg.bar_minutes / self.cfg.expected_hold_min, 1), 2)
        if g.result_points < 0:
            self.losses += 1
        self.active = None
        self.last_exit_bar = len(s.bars)
        self._log("EXIT", g)

    # ---------------- journal / alerts ----------------
    def _log(self, event: str, sig: Signal):
        if self.on_signal:
            try:
                self.on_signal(event, sig)
            except Exception as e:
                print(f"[triggers] alert callback failed: {e}")
        if not self.journal_path:
            return
        try:
            import os
            os.makedirs(os.path.dirname(self.journal_path) or ".", exist_ok=True)
            with open(self.journal_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"event": event, **sig.to_json()}) + "\n")
        except Exception as e:
            print(f"[triggers] journal write failed: {e}")


# =====================================================================================================
# Helper to build 5-min bars from 1-min bars (if the desk keeps 1-min order-flow bars)
# =====================================================================================================


def resample_to_5min(one_min: List[Bar], bar_minutes=5) -> List[Bar]:
    out: List[Bar] = []
    for b in one_min:
        m = (b.t.hour * 60 + b.t.minute) // bar_minutes * bar_minutes
        start = b.t.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0)
        if out and out[-1].t == start:
            x = out[-1]
            x.h, x.l, x.c, x.v, x.delta, x.cvd = max(x.h, b.h), min(x.l, b.l), b.c, x.v + b.v, x.delta + b.delta, b.cvd
        else:
            out.append(Bar(start, b.o, b.h, b.l, b.c, b.v, b.delta, b.cvd))
    return out
