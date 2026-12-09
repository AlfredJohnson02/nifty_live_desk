"""Option-chain and price-action analytics shared by the snapshot and live modes."""
from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class Leg:
    """One side (CE or PE) of one strike."""
    ltp: Optional[float] = None
    oi: Optional[float] = None            # contracts/units (or lakhs in snapshot mode; only ratios matter)
    oi_prev: Optional[float] = None       # OI at previous close, for change in OI
    volume: Optional[float] = None
    bid: Optional[float] = None
    ask: Optional[float] = None
    buy_qty: Optional[float] = None       # total pending buy quantity
    sell_qty: Optional[float] = None      # total pending sell quantity
    depth: Optional[dict] = None          # {"buy": [{price, quantity, orders}x5], "sell": [...]}
    iv: Optional[float] = None
    delta: Optional[float] = None
    gamma: Optional[float] = None
    theta: Optional[float] = None
    vega: Optional[float] = None
    token: Optional[int] = None
    symbol: str = ""
    prev_close: Optional[float] = None    # option's previous-day close (for price change / OI build-up labels)

    @property
    def doi(self):
        if self.oi is None or self.oi_prev is None:
            return None
        return self.oi - self.oi_prev

    @property
    def spread_pct(self):
        if not self.bid or not self.ask:
            return None
        mid = (self.bid + self.ask) / 2
        return (self.ask - self.bid) / mid * 100 if mid else None

    @property
    def imbalance(self):
        if not self.buy_qty or not self.sell_qty:
            return None
        return self.buy_qty / self.sell_qty


@dataclass
class Chain:
    spot: float
    strikes: Dict[int, Dict[str, Leg]] = field(default_factory=dict)   # strike -> {"CE": Leg, "PE": Leg}
    estimated: bool = False      # True when rebuilt from 1-min option candles (no bid/ask; Greeks computed)

    def sorted_strikes(self) -> List[int]:
        return sorted(self.strikes)

    def atm(self, step=50) -> int:
        return int(round(self.spot / step) * step)


def implied_spot(chain: Chain, step=50) -> Optional[float]:
    """Spot from put-call parity at the strike where |CE - PE| is smallest (ignores carry, fine intraday)."""
    best = None
    for k, legs in chain.strikes.items():
        ce, pe = legs.get("CE"), legs.get("PE")
        if ce and pe and ce.ltp is not None and pe.ltp is not None:
            gap = abs(ce.ltp - pe.ltp)
            if best is None or gap < best[0]:
                best = (gap, k + ce.ltp - pe.ltp)
    return best[1] if best else None


def pcr(chain: Chain) -> Optional[float]:
    ce = sum((l["CE"].oi or 0) for l in chain.strikes.values() if "CE" in l)
    pe = sum((l["PE"].oi or 0) for l in chain.strikes.values() if "PE" in l)
    return pe / ce if ce else None


def max_pain(chain: Chain) -> Optional[int]:
    """Strike where option writers' total payout at expiry would be smallest."""
    ks = chain.sorted_strikes()
    best = None
    for settle in ks:
        pain = 0.0
        for k in ks:
            ce, pe = chain.strikes[k].get("CE"), chain.strikes[k].get("PE")
            if ce and ce.oi:
                pain += max(0, settle - k) * ce.oi
            if pe and pe.oi:
                pain += max(0, k - settle) * pe.oi
        if best is None or pain < best[0]:
            best = (pain, settle)
    return best[1] if best else None


def oi_walls(chain: Chain, side: str, n=3):
    """Top-n strikes by OI for one side: calls = resistance, puts = support."""
    rows = [(k, l[side].oi) for k, l in chain.strikes.items() if side in l and l[side].oi]
    return sorted(rows, key=lambda r: r[1], reverse=True)[:n]


def oi_shift_near_atm(chain: Chain, each_side=3, step=50) -> Optional[float]:
    """(Put change in OI) - (Call change in OI) for ATM +/- n strikes.
    Positive = put writers adding / call writers covering = bullish. Negative = bearish."""
    atm = chain.atm(step)
    total, seen = 0.0, False
    for k in range(atm - each_side * step, atm + each_side * step + 1, step):
        legs = chain.strikes.get(k, {})
        ce, pe = legs.get("CE"), legs.get("PE")
        if ce and ce.doi is not None:
            total -= ce.doi
            seen = True
        if pe and pe.doi is not None:
            total += pe.doi
            seen = True
    return total if seen else None


def writing_profile(chain: Chain, step=50, each_side=3):
    """Labels for each strike near ATM: call/put writing or unwinding, from OI change."""
    out = []
    atm = chain.atm(step)
    for k in range(atm - each_side * step, atm + each_side * step + 1, step):
        legs = chain.strikes.get(k)
        if not legs:
            continue
        row = {"strike": k}
        for side in ("CE", "PE"):
            l = legs.get(side)
            if l and l.doi is not None:
                row[side] = ("writing" if l.doi > 0 else "unwinding", l.doi)
        out.append(row)
    return out


def pick_option(chain: Chain, side: str, target_delta: float, max_spread_pct: float, min_oi: float):
    """Strike with |delta| closest to target, passing liquidity filters where data exists."""
    best = None
    for k, legs in chain.strikes.items():
        l = legs.get(side)
        if not l or l.delta is None or l.ltp is None:
            continue
        if l.spread_pct is not None and l.spread_pct > max_spread_pct:
            continue
        if l.oi is not None and min_oi and l.oi < min_oi:
            continue
        score = abs(abs(l.delta) - target_delta)
        if best is None or score < best[0]:
            best = (score, k, l)
    return (best[1], best[2]) if best else (None, None)


# ---------------- Price action (live mode) ----------------

@dataclass
class Candle:
    start: str
    o: float
    h: float
    l: float
    c: float
    v: float = 0.0
    pv: float = 0.0            # sum of price x volume inside the candle (lets a restart rebuild VWAP exactly)


class CandleBuilder:
    """Builds N-minute candles from ticks; keeps session VWAP."""

    def __init__(self, minutes=1):
        self.minutes = minutes
        self.candles: List[Candle] = []
        self.cur: Optional[Candle] = None
        self.pv = 0.0
        self.vol = 0.0

    def _bucket(self, ts):
        m = (ts.hour * 60 + ts.minute) // self.minutes * self.minutes
        return f"{m // 60:02d}:{m % 60:02d}"

    def add(self, ts, price, vol_delta=0.0):
        b = self._bucket(ts)
        closed = None
        if self.cur is None or self.cur.start != b:
            if self.cur is not None:
                self.candles.append(self.cur)
                closed = self.cur
            self.cur = Candle(b, price, price, price, price, 0.0)
        c = self.cur
        c.h, c.l, c.c = max(c.h, price), min(c.l, price), price
        c.v += vol_delta
        c.pv += price * vol_delta
        self.pv += price * vol_delta
        self.vol += vol_delta
        return closed          # the candle that just closed, if any

    @property
    def vwap(self):
        return self.pv / self.vol if self.vol else None
