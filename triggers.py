"""
Trade Triggers: 11 rule-based 5-minute setups for Nifty options buyers, with futures/spot basis correction.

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

import paths as P

import json
import math
from dataclasses import dataclass, field, asdict, fields
from datetime import datetime, time, timedelta
from typing import Callable, Dict, List, Optional, Tuple

# =====================================================================================================
# Settings
# =====================================================================================================


def _default_lot_size() -> int:
    """Nifty lot size from config.py (65 since Jan 2026); 65 if config.py is not importable."""
    try:
        from config import StrategyConfig
        return int(StrategyConfig().lot_size)
    except Exception:
        return 65


# TESTING MODE (data gathering): every signal from every strategy becomes its own paper trade, tracked to its exit.
# These values replace the normal ones below while TriggerConfig.testing_mode is True. None = no limit.
# The daily limits (max_trades_per_day, max_capital_per_day) apply in BOTH modes.
TESTING_OVERRIDES = {
    "stop_after_losses": None,
    "max_per_strategy_per_day": None,
    "strategy_gap_bars": 0,
    "cooldown_bars": 0,
    "max_open_trades": None,
    "merge_confluence": False,
    "dedupe_open_same_strategy": True,
}


@dataclass
class TriggerConfig:
    # Testing mode on = no limits, no merging, every signal tracked (see TESTING_OVERRIDES and eff()).
    # Default from the TESTING_MODE environment variable (same flag as config.py; on unless TESTING_MODE=0).
    # The sidebar toggle changes it live. False restores the normal values below.
    testing_mode: bool = field(default_factory=lambda: __import__("os").getenv("TESTING_MODE", "1") == "1")
    testing_entries_until: time = time(15, 0)  # testing mode: last entry, every day including expiry days
    testing_square_off: time = time(15, 20)    # testing mode: square-off (a 15:00 trade still has time)

    bar_minutes: int = 5
    session_start: time = time(9, 15)
    first_entry: time = time(9, 20)            # never trade the first 5-min candle (both modes)
    or_bars: int = 3                           # opening range = 09:15-09:30 (3 x 5-min)
    # ---- normal (non-testing) values ----
    no_entries_after: time = time(14, 45)
    expiry_no_entries_after: time = time(13, 0)
    square_off: time = time(15, 15)
    stop_after_losses: Optional[int] = 2       # None = no limit
    cooldown_bars: int = 2                     # 10 minutes after an exit
    max_per_strategy_per_day: Optional[int] = 2  # each strategy can fire at most twice a day (None = no limit)
    strategy_gap_bars: int = 6                 # ...and not again within 30 minutes
    max_open_trades: Optional[int] = 1         # one live trade at a time (None = unlimited)
    merge_confluence: bool = True              # strategies agreeing on one candle -> one merged card, +5 score
    dedupe_open_same_strategy: bool = True     # a strategy can't reopen the same direction while its trade is open
    lot_size: int = field(default_factory=_default_lot_size)   # Nifty lot size (65), from config.py

    # ---- AUTOMATIC PAPER-TRADING TEST: every signal is taken at the breakout, up to the daily limits ----
    disabled_strategies: Tuple[str, ...] = ("S3",)   # strategy codes the engine skips (no signals, no trades)
    max_trades_per_day: Optional[int] = 10     # trades OPENED per day (None = no limit)
    max_capital_per_day: Optional[float] = 500000.0   # INR: sum of capital_used of trades opened that day
    capital_target: float = 50000.0            # INR per trade: lots whose cost is closest to this...
    capital_buffer_max: float = 60000.0        # ...without going above this (1 lot is always taken, flagged)
    slippage_points: float = 0.0               # premium points added to the entry and taken off the exit
    track_shadow: bool = True                  # follow signals skipped by a daily limit (kept out of the P&L)
    # exits: stop loss or Target (1:rr_t1) only; the older management styles stay available behind these switches
    use_t2: bool = False                       # Target 2 (1:rr_t2) after Target 1
    use_breakeven: bool = False                # move the stop to entry at Target 1 (needs use_t2)
    use_trailing: bool = False                 # trail under each 5-min candle after Target 1 (needs use_t2)
    use_time_stop: bool = False                # exit if no progress within time_stop_bars candles

    # ---- estimated charges per round trip (verify current rates on your broker's charges page) ----
    brokerage_per_order: float = 20.0          # INR per order (x 2 orders: buy + sell)
    stt_sell_pct: float = 0.1                  # STT, % of the SELL premium turnover
    exchange_txn_pct: float = 0.03503          # NSE transaction charge, % of premium turnover (buy + sell)
    sebi_per_crore: float = 10.0               # SEBI fee, INR per crore of turnover (buy + sell)
    stamp_buy_pct: float = 0.003               # stamp duty, % of the BUY turnover
    gst_pct: float = 18.0                      # GST, % of (brokerage + exchange charge + SEBI fee)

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
    basis_max_dev: float = 75.0                # warn if live basis differs from fair basis by > 75 pts
                                               # (futures routinely trade 30-50 pts over textbook carry)
    risk_free: float = 0.065
    div_yield: float = 0.012

    # ---- effective values: what the engine actually uses (testing overrides applied) ----
    def eff(self, name: str):
        if self.testing_mode and name in TESTING_OVERRIDES:
            return TESTING_OVERRIDES[name]
        return getattr(self, name)

    def entry_cutoff(self, is_expiry: bool) -> time:
        if self.testing_mode:
            return self.testing_entries_until
        return self.expiry_no_entries_after if is_expiry else self.no_entries_after

    def square_off_time(self) -> time:
        return self.testing_square_off if self.testing_mode else self.square_off

    def is_disabled(self, strategy: str) -> bool:
        return bool(strategy) and strategy.split()[0] in tuple(self.disabled_strategies or ())


# =====================================================================================================
# Paper-trade sizing and charges (rupees)
# =====================================================================================================


def inr(x: Optional[float], dec: int = 0, sign: bool = False) -> str:
    """Indian digit grouping: 500000 -> '5,00,000'. None -> '-'."""
    if x is None:
        return "-"
    neg = x < 0
    s = f"{abs(x):.{dec}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    out = whole + (f".{frac}" if frac else "")
    return ("-" if neg else ("+" if sign and x > 0 else "")) + out


def position_size(premium: float, cfg: TriggerConfig) -> Tuple[int, float, float, Optional[str]]:
    """(lots, cost_per_lot, capital_used, flag). Lots whose total cost is CLOSEST to capital_target without going
    above capital_buffer_max; on a tie the fewer lots. Never 0: if one lot alone costs more than the buffer, 1 lot
    is still taken and flagged."""
    lot = int(cfg.lot_size)
    cost = max(float(premium or 0.0), 0.0) * lot
    if cost <= 0:
        return 1, 0.0, 0.0, None
    n_max = int(cfg.capital_buffer_max // cost)
    if n_max < 1:
        return 1, round(cost, 2), round(cost, 2), f"1 lot above Rs {inr(cfg.capital_buffer_max)} buffer"
    best = min(range(1, n_max + 1), key=lambda n: (abs(n * cost - cfg.capital_target), n))
    return best, round(cost, 2), round(best * cost, 2), None


def estimate_charges(entry: float, exit_px: float, qty: int, cfg: TriggerConfig) -> Dict[str, float]:
    """Estimated round-trip charges for buying and selling an option (INR). Verify the rates with your broker."""
    buy, sell = entry * qty, exit_px * qty
    turnover = buy + sell
    brokerage = 2 * cfg.brokerage_per_order
    stt = sell * cfg.stt_sell_pct / 100
    exch = turnover * cfg.exchange_txn_pct / 100
    sebi = turnover * cfg.sebi_per_crore / 1e7
    stamp = buy * cfg.stamp_buy_pct / 100
    gst = (brokerage + exch + sebi) * cfg.gst_pct / 100
    total = brokerage + stt + exch + sebi + stamp + gst
    return {"brokerage": round(brokerage, 2), "stt": round(stt, 2), "exchange": round(exch, 2),
            "sebi": round(sebi, 2), "stamp": round(stamp, 2), "gst": round(gst, 2), "total": round(total, 2)}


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
    estimated: bool = False                    # quotes rebuilt from 1-min option candles (catch-up): no bid/ask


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
    # Market Profile (market_profile.py), optional: levels in SPOT terms [{name, spot, kind}] and the day type
    profile_levels: Optional[List[dict]] = None
    day_type: Optional[str] = None             # e.g. "TREND UP", "NORMAL", "NEUTRAL CENTRE", "NON-TREND"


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
    # analysis fields (testing phase)
    testing_mode: bool = False
    confluence: List[str] = field(default_factory=list)   # other strategies, same candle, same direction
    day_type: Optional[str] = None           # market-profile day type at signal time
    minutes_since_open: Optional[int] = None # signal time minus 09:15
    is_expiry: bool = False
    worst_fut: Optional[float] = None
    max_favourable_pts: Optional[float] = None   # best futures move in the trade direction while open
    max_adverse_pts: Optional[float] = None      # worst futures move in the trade direction while open (<= 0)
    bars_to_exit: Optional[int] = None
    minutes_to_exit: Optional[float] = None
    result_r: Optional[float] = None             # result_points / initial futures risk
    est_pnl_rs_per_lot: Optional[float] = None   # (est. premium exit - premium entry) x lot size
    lot_size: Optional[int] = None
    # where the signal came from
    origin: str = "LIVE"                         # LIVE = found while the desk ran; REPLAY = found on catch-up
    est_prices: bool = False                     # option prices from 1-min candles / estimates (catch-up)
    # automatic paper trade (rupees)
    skip_reason: Optional[str] = None            # why the signal was not traded (SKIPPED)
    shadow: bool = False                         # skipped ONLY by a daily limit: still followed, kept out of P&L
    lots: Optional[int] = None
    qty: Optional[int] = None
    cost_per_lot: Optional[float] = None
    capital_used: Optional[float] = None
    size_flag: Optional[str] = None              # e.g. "1 lot above Rs 60,000 buffer"
    fill_entry: Optional[float] = None           # premium paid (ask at the signal close + slippage)
    exit_premium: Optional[float] = None         # exit level (stop / target / bid at square-off)
    fill_exit: Optional[float] = None            # premium received (exit_premium - slippage)
    exit_est: bool = False                       # exit price from the delta estimate (no option quote)
    gross_pnl: Optional[float] = None
    charges: Optional[float] = None
    charges_detail: Optional[dict] = None
    net_pnl: Optional[float] = None
    pnl_per_lot: Optional[float] = None
    r_multiple: Optional[float] = None           # (fill exit - fill entry) / premium risk: +2.0 target, -1.0 stop
    return_on_capital: Optional[float] = None    # net_pnl / capital_used
    opt_sl_now: Optional[float] = None           # current premium stop (moves only with use_breakeven)
    shadow_phase: Optional[str] = None           # shadow trades: ACTIVE / T1_HIT while followed (status stays SKIPPED)

    @property
    def phase(self) -> str:
        """Trade-management state: the status for real trades, shadow_phase for shadow trades."""
        return (self.shadow_phase or "ACTIVE") if self.shadow else self.status

    @property
    def is_trade(self) -> bool:
        """A real paper trade (opened, counts in the day's P&L)."""
        return self.status in ("ACTIVE", "T1_HIT", "EXITED") and not self.shadow

    @classmethod
    def from_json(cls, d: dict) -> "Signal":
        """Rebuild a Signal from a journal record (unknown keys are ignored)."""
        names = {f.name for f in fields(cls)}
        kw = {k: v for k, v in d.items() if k in names}
        for k in ("created", "valid_until", "exit_time"):
            if isinstance(kw.get(k), str):
                kw[k] = datetime.fromisoformat(kw[k])
        kw.setdefault("reasons", [])
        return cls(**kw)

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
# The 11 strategies. Each looks at the LAST CLOSED bar and returns a draft or None.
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
        for p in s.profile_levels or []:            # market profile levels are SPOT: convert with the basis
            try:
                L.append(Level(p["name"], basis.to_fut(p["spot"]), p["spot"], p.get("kind", "neutral")))
            except (KeyError, TypeError):
                pass
        return L

    def initial_balance(self, s: Snapshot, basis: Basis):
        """IB high / low from the market profile, converted to FUTURES. (None, None) if not available."""
        lv = {p.get("name"): p.get("spot") for p in (s.profile_levels or [])}
        if lv.get("IB high") is None or lv.get("IB low") is None:
            return None, None
        return basis.to_fut(lv["IB high"]), basis.to_fut(lv["IB low"])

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

    # 11 -----------------------------------------------------------------------------------------
    def s11_ib_breakout(self, s, basis, L) -> Optional[Draft]:
        """Initial-balance breakout (after 10:15): strong 5-min close beyond the IB high/low (market profile,
        SPOT converted to futures) + 5 points, with volume, delta, and the previous close inside the IB."""
        cfg, b = self.cfg, s.bars[-1]
        if b.t.time() < time(10, 15) or len(s.bars) < 2:
            return None
        hi, lo = self.initial_balance(s, basis)
        if hi is None:
            return None
        p = s.bars[-2]
        for d, lvl in (("LONG", hi), ("SHORT", lo)):
            broke = (b.c > lvl + cfg.level_buffer) if d == "LONG" else (b.c < lvl - cfg.level_buffer)
            if broke and lo <= p.c <= hi and _strong_close(b, d, cfg)                     and b.v >= cfg.vol_surge * _avg_vol(s.bars, cfg.vol_lookback) and _delta_ok(b, d, cfg.delta_frac):
                stop = (b.l if d == "LONG" else b.h) - _sgn(d) * cfg.stop_buffer
                t1, tl = self._target(b.c, stop, d, L)
                name = "IB high" if d == "LONG" else "IB low"
                return d, stop, t1, [f"5-min close {b.c:,.0f} broke {name} {lvl:,.0f} (spot {basis.to_spot(lvl):,.0f})",
                                     "volume surge and delta agree", f"target {tl}"]
        return None

    def all(self) -> List[Tuple[str, Callable]]:
        return [("S1 ORB breakout", self.s1_orb_breakout), ("S2 ORB retest", self.s2_orb_retest),
                ("S3 Failed breakout", self.s3_failed_breakout), ("S4 VWAP pullback", self.s4_vwap_pullback),
                ("S5 VWAP reclaim/loss", self.s5_vwap_reclaim), ("S6 Value-area return", self.s6_value_area_return),
                ("S7 OI wall break", self.s7_wall_break), ("S8 CVD divergence", self.s8_cvd_divergence),
                ("S9 Absorption", self.s9_absorption), ("S10 Squeeze breakout", self.s10_squeeze_breakout),
                ("S11 IB breakout", self.s11_ib_breakout)]


# =====================================================================================================
# Engine: filters, scoring, option plan, trade management, journal
# =====================================================================================================


class TriggerEngine:
    def __init__(self, cfg: Optional[TriggerConfig] = None, journal_path: Optional[str] = P.data("trade_triggers.jsonl"),
                 on_signal: Optional[Callable[[str, Signal], None]] = None, results_path: Optional[str] = None,
                 on_day_end: Optional[Callable[[dict], None]] = None):
        self.cfg = cfg or TriggerConfig()
        self.basis = Basis(self.cfg)
        self.strats = Strategies(self.cfg)
        self.journal_path = journal_path
        self.on_signal = on_signal                  # callback(event, signal) e.g. to send an alert
        self.signals: List[Signal] = []
        self.open_trades: List[Signal] = []         # every ACTIVE / T1_HIT paper trade, oldest first
        self.shadow_trades: List[Signal] = []       # open SHADOW trades (skipped by a daily limit, still followed)
        self.results_path = results_path            # data/daily_results.csv: one row per session after 15:20
        self.on_day_end = on_day_end                # callback(report) once per session, after the square-off
        self.day_end_done = None                    # date the end-of-day row was written for
        self.losses = 0
        self.last_exit_bar: Optional[int] = None
        self.fired_today: Dict[str, int] = {}
        self.last_fire_bar: Dict[str, int] = {}
        self.day = None
        self.last_bar_time = None
        self.now: Optional[datetime] = None
        self.origin = "LIVE"                       # "REPLAY" while catching up on earlier minutes
        self.session_key = "LIVE"                  # written to the journal (Simulator: "SIM-<seed>")
        self.skip_until: Optional[datetime] = None # minutes up to here were already handled by an earlier run
        self.entry_gate: Optional[Callable[[datetime], bool]] = None   # True = new entries blocked (trade_block.py)

    @property
    def active(self) -> Optional[Signal]:
        """Backward compatibility: the most recent open trade (None if flat)."""
        return self.open_trades[-1] if self.open_trades else None

    # ---------------- daily reset ----------------
    def _maybe_reset(self, now: datetime):
        if self.day != now.date():
            self.day = now.date()
            self.signals, self.open_trades, self.losses = [], [], 0
            self.shadow_trades = []
            self.last_exit_bar, self.fired_today, self.last_bar_time = None, {}, None
            self.last_fire_bar = {}

    # ---------------- public API ----------------
    def on_snapshot(self, s: Snapshot) -> List[Signal]:
        """Call on EVERY poll (~2 s). Updates basis and manages every open trade; evaluates the strategies
        only when a new 5-min bar has closed. Returns signals created by this call."""
        self._maybe_reset(s.now)
        self.now = s.now
        self.basis.update(s.spot, s.fut, s.fut_expiry, s.now)
        if self.skip_until is not None and s.now <= self.skip_until:
            # catch-up over minutes an earlier run already handled: their signals and trade states come from the
            # journal (restore()), so don't evaluate or manage again; just keep the bar clock in step
            if s.bars:
                self.last_bar_time = s.bars[-1].t
            self._maybe_day_end(s)
            return []
        new = []
        for g in list(self.open_trades) + list(self.shadow_trades):   # each trade is managed on its own
            self._manage_tick(s, g)
        if s.bars and s.bars[-1].t != self.last_bar_time:
            self.last_bar_time = s.bars[-1].t
            for g in list(self.open_trades) + list(self.shadow_trades):
                if g in self.open_trades or g in self.shadow_trades:
                    self._manage_bar(s, g)
            new = self._evaluate(s)
        self._maybe_day_end(s)
        return new

    def levels_table(self, s: Snapshot) -> List[dict]:
        """For the UI: every level in futures AND spot terms, nearest first."""
        L = self.strats.levels(s, self.basis)
        return [{"level": l.name, "futures": round(l.fut, 1), "spot": round(l.spot, 1), "kind": l.kind,
                 "distance_pts": round(l.fut - s.fut, 1)} for l in sorted(L, key=lambda l: abs(l.fut - s.fut))]

    # ---------------- evaluation ----------------
    def _time_block(self, s: Snapshot) -> Optional[str]:
        """Entry window: never the first candle; nothing after the cut-off (15:00 in testing mode)."""
        cfg, t = self.cfg, s.bars[-1].t.time() if s.bars else s.now.time()
        cut = cfg.entry_cutoff(bool(s.chain and s.chain.is_expiry))
        if t < cfg.first_entry:
            return f"first candle (no entries before {cfg.first_entry:%H:%M})"
        if t >= cut:
            return f"after {cut:%H:%M} cut-off"
        return None

    def _entry_block(self, s: Snapshot, sig: Signal) -> Optional[str]:
        """Guards checked when a planned signal would open (not the daily limits, see _limit_block).
        Testing mode: only the same-strategy guard."""
        cfg = self.cfg
        if cfg.eff("dedupe_open_same_strategy") and any(
                g.strategy == sig.strategy and g.direction == sig.direction
                for g in self.open_trades + self.shadow_trades):
            return "same strategy already open"
        max_open = cfg.eff("max_open_trades")
        if max_open is not None and len(self.open_trades) >= max_open:
            return "trade already open" if max_open == 1 else f"{max_open} trades already open"
        max_losses = cfg.eff("stop_after_losses")
        if max_losses is not None and self.losses >= max_losses:
            return "loss limit reached"
        cool = cfg.eff("cooldown_bars")
        if cool and self.last_exit_bar is not None and len(s.bars) - self.last_exit_bar < cool:
            return "cooldown"
        return None

    def trades_today(self) -> List[Signal]:
        """Real paper trades opened today (not shadows)."""
        return [g for g in self.signals if g.is_trade]

    def capital_used_today(self) -> float:
        return round(sum(g.capital_used or 0.0 for g in self.trades_today()), 2)

    def _limit_block(self, sig: Signal) -> Optional[str]:
        """Daily limits: max trades opened and max capital deployed (sum of capital_used of trades opened today)."""
        cfg = self.cfg
        n_max = cfg.eff("max_trades_per_day")
        if n_max is not None and len(self.trades_today()) >= n_max:
            return f"daily limit: {n_max} trades"
        cap_max = cfg.max_capital_per_day
        used = self.capital_used_today()
        if cap_max is not None and used + (sig.capital_used or 0.0) > cap_max + 1e-6:
            return f"daily limit: capital Rs {inr(used)} of {inr(cap_max)} used"
        return None

    def _size(self, sig: Signal):
        """Lots / quantity / capital for an automatic paper trade (always at least 1 lot)."""
        cfg = self.cfg
        sig.fill_entry = round(sig.opt_entry + cfg.slippage_points, 2)
        lots, cost, cap, flag = position_size(sig.fill_entry, cfg)
        sig.lots, sig.cost_per_lot, sig.capital_used, sig.size_flag = lots, cost, cap, flag
        sig.qty, sig.lot_size = lots * int(cfg.lot_size), int(cfg.lot_size)
        sig.opt_sl_now = sig.opt_sl
        if flag:
            sig.warnings.append(flag)

    def _skip(self, sig: Signal, reason: str):
        sig.status, sig.skip_reason, sig.exit_reason = "SKIPPED", reason, reason

    def _evaluate(self, s: Snapshot) -> List[Signal]:
        if len(s.bars) < 2 or self.basis.value is None:
            return []
        cfg = self.cfg
        merge = cfg.eff("merge_confluence")
        per_day, gap = cfg.eff("max_per_strategy_per_day"), cfg.eff("strategy_gap_bars")
        L = self.strats.levels(s, self.basis)
        created: List[Signal] = []
        for name, fn in self.strats.all():
            if cfg.is_disabled(name):                  # switched off (e.g. S3): no signals, no trades
                continue
            if per_day is not None and self.fired_today.get(name, 0) >= per_day:
                continue
            if gap and name in self.last_fire_bar and len(s.bars) - self.last_fire_bar[name] < gap:
                continue
            try:
                draft = fn(s, self.basis, L)
            except Exception as e:                     # a buggy rule must never stop the desk
                draft = None
                print(f"[triggers] {name} error: {e}")
            if not draft:
                continue
            if merge:
                # normal mode: another strategy agreeing with a signal made on THIS candle -> merge, don't duplicate
                same = [x for x in created if x.direction == draft[0]]
                if same:
                    same[0].reasons.append(f"confluence: {name} agrees ({draft[3][0]})")
                    same[0].score = min(100, same[0].score + 5)
                    same[0].confluence.append(name)
                    self.fired_today[name] = self.fired_today.get(name, 0) + 1
                    self.last_fire_bar[name] = len(s.bars)
                    continue
            sig = self._build(name, draft, s)
            if sig is None:
                continue
            if any(x.id == sig.id for x in self.signals):    # already known (restored from the journal): no duplicate
                continue
            self.fired_today[name] = self.fired_today.get(name, 0) + 1
            self.last_fire_bar[name] = len(s.bars)
            created.append(sig)
        if not merge:
            # testing mode: every strategy keeps its own trade and score; record the overlap instead
            for sig in created:
                sig.confluence = [x.strategy for x in created if x is not sig and x.direction == sig.direction]
        tblock = self._time_block(s)
        for sig in created:
            if tblock:                                 # still recorded, so late / early signals can be studied
                self._skip(sig, tblock)
            elif sig.status != "SKIPPED" and self.entry_gate is not None and self.entry_gate(s.now):
                self._skip(sig, "Blocked – not taken")  # kill switch: "Block further trades today"
            elif sig.status == "SKIPPED":              # could not be planned: reason kept
                sig.skip_reason = sig.exit_reason
            else:
                block = self._entry_block(s, sig)
                if block:
                    self._skip(sig, block)
                else:
                    self._size(sig)                    # fill at the ask when the signal candle closes
                    limit = self._limit_block(sig)
                    if limit:                          # daily limit: SKIPPED, but followed as a shadow trade
                        self._skip(sig, limit)
                        if cfg.track_shadow:
                            sig.shadow, sig.exit_reason = True, None
                            self.shadow_trades.append(sig)
                    else:
                        sig.status = "ACTIVE"
                        self.open_trades.append(sig)
            self.signals.append(sig)
            self._log("SKIPPED" if sig.status == "SKIPPED" else "SIGNAL", sig)
        return created

    BREAKOUT_STRATS = ("S1", "S2", "S4", "S7", "S10", "S11")     # favoured on trend days
    FADE_STRATS = ("S3", "S8", "S9")                             # favoured on balanced days

    def _day_type_adj(self, name: Optional[str], day_type: Optional[str]) -> int:
        if not name or not day_type:
            return 0
        code, dt = name.split()[0], day_type.upper()
        if dt.startswith("TREND"):
            sign = 1
        elif dt == "NORMAL" or dt.startswith("NEUTRAL CENTRE") or dt.startswith("NON-TREND"):
            sign = -1
        else:
            return 0
        if code in self.BREAKOUT_STRATS:
            return 10 * sign
        if code in self.FADE_STRATS:
            return -10 * sign
        return 0

    def _score(self, d: str, s: Snapshot, b: Bar, name: Optional[str] = None) -> Tuple[int, List[str]]:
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
        adj = self._day_type_adj(name, s.day_type)
        if adj:
            pts += adj; why.append(f"day type {s.day_type.capitalize()} ({adj:+d})")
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
        score, why = self._score(d, s, b, name)
        bs = self.basis.value
        closed_at = b.t + timedelta(minutes=cfg.bar_minutes)    # signal time = candle CLOSE
        sig = Signal(id=f"{closed_at:%Y%m%d-%H%M}-{name.split()[0]}", strategy=name, direction=d, created=closed_at,
                     fut_entry=round(entry, 1), fut_stop=round(stop, 1), fut_t1=round(t1, 1), fut_t2=round(t2, 1),
                     spot_entry=round(entry - bs, 1), spot_stop=round(stop - bs, 1), spot_t1=round(t1 - bs, 1),
                     basis=round(bs, 1), score=score, reasons=reasons + why, trail=round(stop, 1), best_fut=entry,
                     worst_fut=entry, testing_mode=cfg.testing_mode, day_type=s.day_type,
                     is_expiry=bool(s.chain and s.chain.is_expiry), lot_size=cfg.lot_size,
                     origin=self.origin, est_prices=bool(s.chain and getattr(s.chain, "estimated", False)),
                     minutes_since_open=int((closed_at - datetime.combine(closed_at.date(), cfg.session_start))
                                            .total_seconds() // 60))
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
            sig.exit_reason = "no option chain: cannot price the paper trade"
            return False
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

    # ---------------- restore (resume after a restart) ----------------
    def restore(self, records: List[dict], until: datetime, coverage_end: Optional[datetime] = None) -> int:
        """Rebuild today's signals and open paper trades from journal records (this session only), using each
        signal's latest state logged before `until`. Minutes up to `coverage_end` (and up to the last journal entry)
        were handled by an earlier run, so the catch-up replay won't evaluate or manage them again.
        Returns the number of signals restored."""
        def when(r):
            for k in ("logged_at", "exit_time", "created"):
                if r.get(k):
                    try:
                        return datetime.fromisoformat(r[k])
                    except ValueError:
                        pass
            return None
        latest: Dict[str, dict] = {}
        last_seen: Optional[datetime] = None
        for r in records:
            if str(r.get("event", "")).startswith("USER_") or not r.get("id") or not r.get("strategy"):
                continue
            w = when(r)
            if w is None or w.date() != until.date() or w > until:     # records AT until came from minutes before it
                continue
            latest[r["id"]] = r
            last_seen = w if last_seen is None or w > last_seen else last_seen
        sigs = []
        for r in latest.values():
            try:
                sigs.append(Signal.from_json(r))
            except (TypeError, ValueError):
                continue
        sigs.sort(key=lambda g: (g.created, g.strategy))
        day0 = datetime.combine(until.date(), self.cfg.session_start)
        bar_ix = lambda t: int((t - day0).total_seconds() // (self.cfg.bar_minutes * 60))
        self.day = until.date()
        self.signals = sigs
        self.open_trades = [g for g in sigs if g.status in ("ACTIVE", "T1_HIT") and not g.shadow]
        self.shadow_trades = [g for g in sigs if g.shadow and g.exit_time is None]
        self.losses = sum(1 for g in sigs if g.status == "EXITED" and not g.shadow and
                          ((g.net_pnl if g.net_pnl is not None else g.result_points) or 0) < 0)
        self.fired_today, self.last_fire_bar = {}, {}
        for g in sigs:
            for name in [g.strategy] + ([] if g.testing_mode else list(g.confluence)):
                self.fired_today[name] = self.fired_today.get(name, 0) + 1
                self.last_fire_bar[name] = bar_ix(g.created)
        exits = [g.exit_time for g in sigs if g.exit_time]
        self.last_exit_bar = bar_ix(max(exits)) if exits else None
        cover = [t for t in (coverage_end, last_seen) if t is not None]
        self.skip_until = max(cover) if cover else None
        return len(sigs)

    # ---------------- display ----------------
    def premium_now(self, sig: Signal, fut_now: float) -> Optional[float]:
        """Estimated option premium from the futures move since entry (delta approximation)."""
        if not sig.opt_entry or sig.opt_delta is None:
            return None
        return round(sig.opt_entry + abs(sig.opt_delta) * (fut_now - sig.fut_entry) * _sgn(sig.direction), 2)

    def trade_card(self, sig: Signal) -> str:
        """Plain-text trade card: option, entry, stop, target (1:2), lots / qty / capital, exit and P&L,
        with the futures | spot levels."""
        cfg = self.cfg
        side_word = "CALL (CE)" if sig.direction == "LONG" else "PUT (PE)"
        approx = "≈" if sig.est_prices else ""
        status = sig.status + (" · SHADOW (daily limit)" if sig.shadow else "")
        L = [f"{sig.created:%H:%M}  {sig.strategy}  ->  BUY {side_word}   score {sig.score}/100   [{status}]"
             + ("   (found on catch-up)" if sig.origin == "REPLAY" else "")]
        if sig.option and sig.opt_entry:
            r = sig.opt_entry - sig.opt_sl
            L += [f"  Option     : {sig.option}  (delta {sig.opt_delta:+.2f})",
                  f"  Entry      : Rs {approx}{sig.opt_entry:,.2f}   (ask at the signal close"
                  + (f"; fill {sig.fill_entry:,.2f} with slippage" if sig.fill_entry not in (None, sig.opt_entry) else "")
                  + ")",
                  f"  Stop loss  : Rs {sig.opt_sl:,.2f}   (risk Rs {r:,.2f} = {r / sig.opt_entry:.0%})",
                  f"  Target 1:{cfg.rr_t1:g} : Rs {sig.opt_t1:,.2f}"]
            if cfg.use_t2 and sig.opt_t2:
                L.append(f"  Target 2   : Rs {sig.opt_t2:,.2f}   (1:{cfg.rr_t2:g})")
            if sig.lots:
                L.append(f"  Size       : {sig.lots} lots x {sig.lot_size or cfg.lot_size} = qty {sig.qty}, "
                         f"capital Rs {inr(sig.capital_used)}" + (f"   ⚠ {sig.size_flag}" if sig.size_flag else ""))
        elif sig.option:
            L.append(f"  Option     : {sig.option} -> not tradable: {sig.skip_reason or sig.exit_reason}")
        else:
            L.append("  Option     : (no option plan) levels below are for the underlying")
        t1_spot = sig.fut_t1 - sig.basis
        L += [f"  Nifty levels (futures | spot, basis {sig.basis:+.0f}):",
              f"     entry {sig.fut_entry:,.0f} | {sig.spot_entry:,.0f}    stop {sig.fut_stop:,.0f} | {sig.spot_stop:,.0f}"
              f"    target {sig.fut_t1:,.0f} | {t1_spot:,.0f}"
              + (f"    T2 {sig.fut_t2:,.0f} | {sig.fut_t2 - sig.basis:,.0f}" if cfg.use_t2 else ""),
              "  Why        : " + "; ".join(sig.reasons[:4])]
        if sig.origin == "REPLAY" or sig.est_prices:
            L.append("  Origin     : " + ("found on catch-up (the desk was not running at the signal time)"
                                          if sig.origin == "REPLAY" else "live")
                     + ("; ≈ option prices from 1-min candles (no bid-ask)" if sig.est_prices else ""))
        if sig.confluence:
            L.append("  Confluence : " + ", ".join(sig.confluence) + " fired on the same candle, same direction")
        if sig.warnings:
            L.append("  Warnings   : " + "; ".join(sig.warnings))
        if sig.status == "SKIPPED":
            L.append(f"  Skipped    : {sig.skip_reason or sig.exit_reason}"
                     + ("  (followed as a shadow trade, not in the day's P&L)" if sig.shadow else ""))
        if sig.exit_time:
            if sig.net_pnl is not None:
                L.append(f"  Exit       : {sig.exit_time:%H:%M} {sig.exit_reason} at Rs {'≈' if sig.exit_est else ''}"
                         f"{sig.exit_premium:,.2f} (fut {sig.exit_fut:,.0f})")
                L.append(f"  P&L        : gross Rs {inr(sig.gross_pnl, sign=True)} - charges Rs {inr(sig.charges)} = "
                         f"NET Rs {inr(sig.net_pnl, sign=True)}   ({sig.r_multiple:+.2f}R, "
                         f"{(sig.return_on_capital or 0):+.1%} on capital)")
            else:
                L.append(f"  Result     : {sig.exit_reason} at fut {sig.exit_fut:,.0f}: {sig.result_points:+.0f} pts")
            L.append(f"  Excursion  : best {sig.max_favourable_pts or 0:+.0f} pts, worst {sig.max_adverse_pts or 0:+.0f} pts,"
                     f" exit after {sig.minutes_to_exit or 0:.0f} min")
        return "\n".join(L)

    # ---------------- trade management ----------------
    def _track_extremes(self, g: Signal, px: float):
        d = _sgn(g.direction)
        g.best_fut = px if g.best_fut is None else (max(g.best_fut, px) if d > 0 else min(g.best_fut, px))
        g.worst_fut = px if g.worst_fut is None else (min(g.worst_fut, px) if d > 0 else max(g.worst_fut, px))
        g.max_favourable_pts = round(max((g.best_fut - g.fut_entry) * d, 0.0), 1)
        g.max_adverse_pts = round(min((g.worst_fut - g.fut_entry) * d, 0.0), 1)

    def option_bid(self, g: Signal, s: Snapshot) -> Tuple[Optional[float], bool]:
        """(price you could sell at now, estimated?). The live BID of the trade's strike; in catch-up replay
        (1-min option candles, no bid) the 1-min close; the delta estimate only if the strike has no quote."""
        if g.strike is None or not g.side:
            return None, True
        q = s.chain.quotes.get((g.strike, g.side)) if s.chain and s.chain.quotes else None
        if q is not None and q.bid:
            return float(q.bid), bool(s.chain.estimated)
        if q is not None and q.ltp:
            return float(q.ltp), True
        return self.premium_now(g, s.fut), True

    def _manage_tick(self, s: Snapshot, g: Optional[Signal] = None):
        g = g or self.active
        if g is None:
            return
        cfg = self.cfg
        d = _sgn(g.direction)
        px = s.fut
        self._track_extremes(g, px)
        if g.opt_entry is None:                         # (old journal record without an option plan)
            if (px - g.trail) * d <= 0:
                self._exit(g, s, px, "STOP LOSS")
            elif (px - g.fut_t1) * d >= 0:
                self._exit(g, s, px, f"TARGET 1:{cfg.rr_t1:g}")
            elif s.now.time() >= cfg.square_off_time():
                self._exit(g, s, px, f"SQUARE-OFF {cfg.square_off_time():%H:%M}")
            return
        bid, est = self.option_bid(g, s)
        if bid is None:
            return
        stop = g.opt_sl_now if g.opt_sl_now is not None else g.opt_sl
        ph = g.phase
        if bid <= stop:
            self._exit(g, s, px, "STOP LOSS" if ph != "T1_HIT" else "STOP (after T1)", stop, est)
        elif cfg.use_t2 and ph == "T1_HIT" and g.opt_t2 and bid >= g.opt_t2:
            self._exit(g, s, px, f"TARGET 2 1:{cfg.rr_t2:g}", g.opt_t2, est)
        elif ph == "ACTIVE" and bid >= g.opt_t1:
            if not cfg.use_t2:
                self._exit(g, s, px, f"TARGET 1:{cfg.rr_t1:g}", g.opt_t1, est)
            else:
                if g.shadow:
                    g.shadow_phase = "T1_HIT"
                else:
                    g.status = "T1_HIT"
                if cfg.use_breakeven:
                    g.opt_sl_now = g.opt_entry
                    g.trail = g.fut_entry
                self._log("T1_HIT", g)
        elif cfg.use_trailing and ph == "T1_HIT" and (px - g.trail) * d <= 0:
            self._exit(g, s, px, "TRAIL STOP", bid, est)
        elif s.now.time() >= cfg.square_off_time():
            self._exit(g, s, px, f"SQUARE-OFF {cfg.square_off_time():%H:%M}", bid, est)

    def _manage_bar(self, s: Snapshot, g: Optional[Signal] = None):
        g = g or self.active
        if not g:
            return
        g.bars_held += 1
        cfg = self.cfg
        d = _sgn(g.direction)
        b = s.bars[-1]
        if cfg.use_trailing and g.phase == "T1_HIT":    # trail under each completed 5-min candle
            new = (b.l - cfg.stop_buffer / 2) if d > 0 else (b.h + cfg.stop_buffer / 2)
            if (new - g.trail) * d > 0:
                g.trail = round(new, 1)
                self._log("TRAIL", g)
        if cfg.use_time_stop and g.phase == "ACTIVE" and g.bars_held >= cfg.time_stop_bars:
            risk = abs(g.fut_entry - g.fut_stop)
            if (g.best_fut - g.fut_entry) * d < 0.5 * risk:
                bid, est = self.option_bid(g, s)
                self._exit(g, s, b.c, f"TIME STOP (no progress in {cfg.time_stop_bars * cfg.bar_minutes} min)",
                           bid, est)

    def _exit(self, g: Signal, s: Snapshot, px: float, reason: str, premium: Optional[float] = None,
              est: bool = False):
        """Close a paper (or shadow) trade. premium = the exit level (stop / target) or the bid."""
        cfg = self.cfg
        d = _sgn(g.direction)
        if not g.shadow:
            g.status = "EXITED"
        g.exit_time, g.exit_fut, g.exit_reason = s.now, round(px, 1), reason
        g.result_points = round((px - g.fut_entry) * d, 1)
        self._track_extremes(g, px)
        risk = abs(g.fut_entry - g.fut_stop)
        g.result_r = round(g.result_points / risk, 2) if risk else None
        g.bars_to_exit = g.bars_held
        g.minutes_to_exit = round((s.now - g.created).total_seconds() / 60, 1)
        lot = g.lot_size or cfg.lot_size
        if premium is not None and g.opt_entry and g.lots:
            g.exit_premium, g.exit_est = round(premium, 2), bool(est)
            g.est_opt_exit = g.exit_premium
            g.fill_exit = round(max(premium - cfg.slippage_points, 0.0), 2)
            fill_in = g.fill_entry if g.fill_entry is not None else g.opt_entry
            g.gross_pnl = round((g.fill_exit - fill_in) * g.lots * lot, 2)
            ch = estimate_charges(fill_in, g.fill_exit, g.qty or g.lots * lot, cfg)
            g.charges_detail, g.charges = ch, ch["total"]
            g.net_pnl = round(g.gross_pnl - g.charges, 2)
            g.pnl_per_lot = round(g.net_pnl / g.lots, 2)
            prem_risk = g.opt_entry - g.opt_sl if g.opt_sl is not None else None
            g.r_multiple = round((g.fill_exit - fill_in) / prem_risk, 2) if prem_risk else None
            g.return_on_capital = round(g.net_pnl / g.capital_used, 4) if g.capital_used else None
            g.est_pnl_rs_per_lot = round((g.fill_exit - fill_in) * lot, 0)
        elif g.opt_entry and g.opt_delta:
            g.est_opt_exit = round(g.opt_entry + abs(g.opt_delta) * g.result_points, 2)
            g.est_pnl_rs_per_lot = round((g.est_opt_exit - g.opt_entry) * lot, 0)
        if g.shadow:
            g.shadow_phase = "EXITED"
            if g in self.shadow_trades:
                self.shadow_trades.remove(g)
        else:
            if (g.net_pnl if g.net_pnl is not None else g.result_points) < 0:
                self.losses += 1
            if g in self.open_trades:
                self.open_trades.remove(g)             # only this trade closes; the others carry on
            self.last_exit_bar = len(s.bars)
        self._log("EXIT", g)

    # ---------------- end of the session ----------------
    def _maybe_day_end(self, s: Snapshot):
        """After the square-off with every trade (and shadow) closed: one row in daily_results.csv and the
        on_day_end callback (end-of-day email), once per session."""
        if self.day_end_done == s.now.date() or s.now.time() < self.cfg.square_off_time():
            return
        if self.open_trades or self.shadow_trades or not s.bars:
            return
        self.day_end_done = s.now.date()
        try:
            import paper_results as PR
            rep = PR.day_report([g.to_json() for g in self.signals], self.cfg)
            row = PR.daily_row(s.now.date(), rep, self.session_key)
            if self.results_path:
                PR.write_daily_row(self.results_path, row)
        except Exception as e:
            print(f"[triggers] end-of-day results failed: {e}")
            return
        if self.on_day_end:
            try:
                self.on_day_end(rep)
            except Exception as e:
                print(f"[triggers] end-of-day callback failed: {e}")

    # ---------------- journal / alerts ----------------
    def _log(self, event: str, sig: Signal):
        if self.on_signal:
            try:
                self.on_signal(event, sig)
            except Exception as e:
                print(f"[triggers] alert callback failed: {e}")
        if not self.journal_path:
            return
        import os
        if P.before_start(sig.created, os.path.dirname(os.path.abspath(self.journal_path))):
            if not getattr(self, "_pre_start_noted", False):        # one log line, then silently dropped
                self._pre_start_noted = True
                print(f"[triggers] {sig.created:%Y-%m-%d} is before the history start date: not journaled")
            return
        try:
            os.makedirs(os.path.dirname(self.journal_path) or ".", exist_ok=True)
            with open(self.journal_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"event": event, **sig.to_json(), "session": self.session_key,
                                    "logged_at": (self.now or datetime.now()).isoformat()}) + "\n")
        except Exception as e:
            print(f"[triggers] journal write failed: {e}")


# =====================================================================================================
# Per-strategy statistics (today from the engine, "since start" from the journal)
# =====================================================================================================


ALL_STRATEGIES = ["S1 ORB breakout", "S2 ORB retest", "S3 Failed breakout", "S4 VWAP pullback",
                  "S5 VWAP reclaim/loss", "S6 Value-area return", "S7 OI wall break", "S8 CVD divergence",
                  "S9 Absorption", "S10 Squeeze breakout", "S11 IB breakout"]


def strategy_summary(records: List[dict], disabled=()) -> List[dict]:
    """records: signal dicts (Signal.to_json()). One row per strategy that appears, in S1..S11 order.
    A win/loss is an EXITED trade with net P&L (or, for older rows, result_points) > 0 / < 0.
    disabled: strategy codes switched off (e.g. ("S3",)): always listed, as "S3 Failed breakout: disabled"."""
    disabled = tuple(disabled or ())
    rows: Dict[str, dict] = {}
    for name in ALL_STRATEGIES:
        if name.split()[0] in disabled:
            rows[name] = {"Strategy": name, "Signals": 0, "Skipped": 0, "Open": 0, "Exited": 0, "Wins": 0,
                          "Losses": 0, "_pts": 0.0, "_r": [], "_rs": 0.0, "_rs_n": 0}
    for r in records:
        name = r.get("strategy")
        if not name:
            continue
        x = rows.setdefault(name, {"Strategy": name, "Signals": 0, "Skipped": 0, "Open": 0, "Exited": 0,
                                   "Wins": 0, "Losses": 0, "_pts": 0.0, "_r": [], "_rs": 0.0, "_rs_n": 0})
        x["Signals"] += 1
        st = r.get("status")
        if st == "SKIPPED":
            x["Skipped"] += 1
        elif st in ("ACTIVE", "T1_HIT", "TRIGGERED"):
            x["Open"] += 1
        elif st == "EXITED":
            x["Exited"] += 1
            p = r.get("result_points") or 0.0
            w = r["net_pnl"] if r.get("net_pnl") is not None else p
            x["Wins"] += w > 0
            x["Losses"] += w < 0
            x["_pts"] += p
            rr = r.get("r_multiple") if r.get("r_multiple") is not None else r.get("result_r")
            if rr is not None:
                x["_r"].append(rr)
            if r.get("net_pnl") is not None:
                x["_rs"] += r["net_pnl"]; x["_rs_n"] += 1
    out = []
    order = lambda n: (int(n.split()[0][1:]) if n.split()[0][1:].isdigit() else 99, n)
    for name in sorted(rows, key=order):
        x = rows[name]
        decided = x["Wins"] + x["Losses"]
        label = name + (": disabled" if name.split()[0] in disabled else "")
        out.append({"Strategy": label, "Signals": x["Signals"], "Skipped": x["Skipped"], "Open": x["Open"],
                    "Wins": x["Wins"], "Losses": x["Losses"],
                    "Win rate %": round(100 * x["Wins"] / decided, 0) if decided else None,
                    "Total pts": round(x["_pts"], 1),
                    "Avg R": round(sum(x["_r"]) / len(x["_r"]), 2) if x["_r"] else None,
                    "Net P&L Rs": round(x["_rs"]) if x["_rs_n"] else None})
    return out


def journal_final_states(path: Optional[str]) -> List[dict]:
    """Latest engine record per signal id from a journal file (all days). User notes are ignored."""
    import os
    last: Dict[str, dict] = {}
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if '"USER_' in line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("id"):
                    last[r["id"]] = r
    except OSError:
        return []
    return list(last.values())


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
