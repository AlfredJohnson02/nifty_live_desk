"""Approximate volume footprint / order flow for Nifty FUTURES (the index itself has no volume).

Indian retail feeds send snapshots (about 1 per second at best), not every trade, so the exchange does not
tell us which side was the aggressor. Each poll we take the volume traded since the last poll and classify it:
  - last price at/above the previous best ask  -> buyers lifted the offer (BUY volume)
  - last price at/below the previous best bid  -> sellers hit the bid   (SELL volume)
  - in between: tick rule (up-tick = buy, down-tick = sell, unchanged = same side as last time)
So delta, CVD and the footprint are ESTIMATES. Use them as a confirmation filter, never on their own.

With the Upstox WebSocket (ws_feed.py) the collector calls on_tick() for EVERY futures update instead: the volume
of an update = change in cumulative volume traded today, classified against the best bid/ask just before it.
Those bars are marked source="ws" (REST-poll bars stay "rest"; a bar with both is "mixed").

Per 1-minute bar it keeps: buy/sell volume at each price bucket, delta, cumulative delta (CVD), POC,
stacked imbalances, absorption and delta divergence. Every closed bar is appended to
data/footprint_YYYY-MM-DD.csv for later study in Excel/pandas.
"""
import paths as P
import csv
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class FlowBar:
    start: str                                   # "HH:MM"
    o: float
    h: float
    l: float
    c: float
    buy: float = 0.0
    sell: float = 0.0
    levels: Dict[float, List[float]] = field(default_factory=dict)   # bucket price -> [buy_vol, sell_vol]
    cvd_end: float = 0.0
    estimated: bool = False                      # True = estimated from a 1-min candle (desk was off), see below
    source: str = "rest"                         # rest (2 s polls) / ws (every WebSocket tick) / mixed / estimated

    @property
    def vol(self):
        return self.buy + self.sell

    @property
    def delta(self):
        return self.buy - self.sell

    @property
    def delta_pct(self):
        return self.delta / self.vol * 100 if self.vol else 0.0

    @property
    def poc(self):
        if not self.levels:
            return None
        return max(self.levels, key=lambda p: sum(self.levels[p]))


class OrderFlow:
    def __init__(self, bucket_points=5.0, imbalance_ratio=3.0, min_level_vol=0.0, log_dir=P.DATA_DIR, day=None):
        self.bucket = bucket_points
        self.ratio = imbalance_ratio
        self.min_level_vol = min_level_vol
        self.bars: List[FlowBar] = []
        self.cur: Optional[FlowBar] = None
        self.cvd = 0.0
        self.prev_px = self.prev_bid = self.prev_ask = None
        self.last_side = 1
        self.log_path = os.path.join(log_dir, f"footprint_{day}.csv") if day else None
        self.tick_mode = False                   # True while the WebSocket feeds on_tick(): on_event adds no volume
        self.prev_cum = None                     # cumulative volume of the previous tick (on_tick)
        self.ticks = 0
        self._closed: List[FlowBar] = []         # bars closed by on_tick, handed out by the next on_event
        self.book: Optional[dict] = None         # latest real order book (on_depth): total and top-5 imbalance

    # ---------------------------------------------------------------- feed every poll
    def _close_cur(self):
        self.cur.cvd_end = self.cvd
        self.bars.append(self.cur)
        self._log(self.cur)
        return self.cur

    def _add_volume(self, b: FlowBar, price, vol):
        side = self._classify(price)
        lvl = round(price / self.bucket) * self.bucket
        cell = b.levels.setdefault(lvl, [0.0, 0.0])
        if side > 0:
            b.buy += vol; cell[0] += vol; self.cvd += vol
        else:
            b.sell += vol; cell[1] += vol; self.cvd -= vol
        self.last_side = side

    def on_event(self, ts, price, vol_delta, bid=None, ask=None):
        """Returns the FlowBar that just closed (once a minute), else None.
        In tick mode (WebSocket) the ticks already built the bars: this only closes the bar when the clock has moved
        to a new minute and hands the strategy the bar that closed; it adds no volume."""
        if self.tick_mode:
            return self._on_event_ticks(ts, price)
        start = ts.strftime("%H:%M")
        closed = None
        if self.cur is None or self.cur.start != start:
            if self.cur is not None:
                closed = self._close_cur()
            self.cur = FlowBar(start, price, price, price, price)
        b = self.cur
        b.h, b.l, b.c = max(b.h, price), min(b.l, price), price
        if vol_delta and vol_delta > 0:
            if b.source == "ws":
                b.source = "mixed"
            self._add_volume(b, price, vol_delta)
        self.prev_px = price
        self.prev_bid, self.prev_ask = bid or self.prev_bid, ask or self.prev_ask
        return closed

    # ---------------------------------------------------------------- feed every WebSocket tick
    def set_tick_mode(self, on: bool):
        """Switch between ticks (WebSocket) and 2 s polls (REST). Entering tick mode drops the cumulative-volume
        baseline, so volume already counted by the polls is not counted again."""
        on = bool(on)
        if on != self.tick_mode:
            self.tick_mode = on
            self.prev_cum = None

    def on_tick(self, ts, price, cum_vol, bid=None, ask=None):
        """One futures update. Volume = change in cumulative volume traded today (zero or negative = none; a drop,
        e.g. a new day, resets the baseline). Classified against the best bid/ask BEFORE this update:
        price >= previous ask -> BUY, <= previous bid -> SELL, in between -> tick rule. Returns the bar that closed
        (when this tick starts a new minute), else None. ts = exchange time (IST)."""
        if not price:
            return None
        start = ts.strftime("%H:%M")
        closed = None
        if self.cur is None or start > self.cur.start:
            if self.cur is not None:
                closed = self._close_cur()
                self._closed.append(closed)
            self.cur = FlowBar(start, price, price, price, price, source="ws")
        b = self.cur                             # a late tick (older minute) counts in the current bar
        b.h, b.l, b.c = max(b.h, price), min(b.l, price), price
        vol = 0.0
        if cum_vol is not None:
            if self.prev_cum is None or cum_vol < 0.5 * self.prev_cum:
                self.prev_cum = cum_vol          # first tick / day reset: new baseline, no volume
            elif cum_vol > self.prev_cum:
                vol = float(cum_vol - self.prev_cum)
                self.prev_cum = cum_vol
            # a small drop (an out-of-order update) is ignored and keeps the baseline: nothing counted twice
        if vol > 0:
            if b.source == "rest":
                b.source = "mixed"
            self._add_volume(b, price, vol)
        self.ticks += 1
        self.prev_px = price
        self.prev_bid, self.prev_ask = bid or self.prev_bid, ask or self.prev_ask
        return closed

    def _on_event_ticks(self, ts, price):
        start = ts.strftime("%H:%M")
        if self.cur is None:
            self.cur = FlowBar(start, price, price, price, price, source="ws")
        elif start > self.cur.start:             # no tick yet in the new minute: close the old bar on the clock
            self._closed.append(self._close_cur())
            self.cur = FlowBar(start, price, price, price, price, source="ws")
        out = self._closed[-1] if self._closed else None
        self._closed = []
        return out

    def on_depth(self, tbq=None, tsq=None, depth=None):
        """Real order book from the WebSocket: total buy/sell quantity and the top-5 levels."""
        d = depth or {}
        b5 = sum((x or {}).get("quantity") or 0 for x in (d.get("buy") or [])[:5])
        s5 = sum((x or {}).get("quantity") or 0 for x in (d.get("sell") or [])[:5])
        self.book = {"total_ratio": (tbq / tsq) if tbq and tsq else None,
                     "top5_ratio": (b5 / s5) if b5 and s5 else None,
                     "top5_buy": b5, "top5_sell": s5, "tbq": tbq, "tsq": tsq}
        return self.book

    def _classify(self, price):
        if self.prev_ask and price >= self.prev_ask:
            return 1
        if self.prev_bid and price <= self.prev_bid:
            return -1
        if self.prev_px is not None and price != self.prev_px:
            return 1 if price > self.prev_px else -1
        return self.last_side

    # ---------------------------------------------------------------- session volume profile
    def session_profile(self):
        """Buy/sell volume per price bucket for the whole session so far (closed bars + current bar)."""
        prof = {}
        for b in self.bars + ([self.cur] if self.cur else []):
            for p, (bv, sv) in b.levels.items():
                cell = prof.setdefault(p, [0.0, 0.0])
                cell[0] += bv; cell[1] += sv
        return prof

    def value_area(self, pct=0.70):
        """Session POC and the value area (the price range holding ~70% of volume), like a market profile."""
        prof = self.session_profile()
        if not prof:
            return None
        tot = {p: v[0] + v[1] for p, v in prof.items()}
        prices = sorted(tot)
        poc = max(tot, key=tot.get)
        total, i = sum(tot.values()), prices.index(poc)
        lo = hi = i
        inside = tot[poc]
        while inside < pct * total and (lo > 0 or hi < len(prices) - 1):
            up = tot[prices[hi + 1]] if hi < len(prices) - 1 else -1
            dn = tot[prices[lo - 1]] if lo > 0 else -1
            if up >= dn:
                hi += 1; inside += up
            else:
                lo -= 1; inside += dn
        return {"poc": poc, "val": prices[lo], "vah": prices[hi]}

    # ---------------------------------------------------------------- signals
    def stacked_imbalances(self, bar: FlowBar):
        """Price buckets where one side traded >= ratio x the other (and the bucket has real volume)."""
        buys, sells = [], []
        for p, (bv, sv) in sorted(bar.levels.items()):
            if bv + sv < self.min_level_vol:
                continue
            if bv >= self.ratio * max(sv, 1):
                buys.append(p)
            elif sv >= self.ratio * max(bv, 1):
                sells.append(p)
        return buys, sells

    def absorption(self, bar: FlowBar, avg_vol):
        """Heavy volume, small body, and price did NOT follow the delta: someone is soaking up the orders."""
        if not avg_vol or bar.vol < 1.5 * avg_vol:
            return None
        body = abs(bar.c - bar.o)
        rng = max(bar.h - bar.l, 1e-9)
        if body / rng > 0.35:
            return None
        if bar.delta_pct <= -20 and bar.c >= bar.o:
            return "BUY_ABSORPTION"      # sellers hit hard, price held -> buyers absorbing (bullish)
        if bar.delta_pct >= 20 and bar.c <= bar.o:
            return "SELL_ABSORPTION"     # buyers lifted hard, price held -> sellers absorbing (bearish)
        return None

    def divergence(self, lookback=10):
        """New high made on falling CVD (bearish) or new low on rising CVD (bullish), over the last N bars."""
        if len(self.bars) < lookback:
            return None
        win = self.bars[-lookback:]
        last, prior = win[-1], win[:-1]
        if last.h >= max(b.h for b in prior) and last.cvd_end < max(b.cvd_end for b in prior):
            return "BEARISH"
        if last.l <= min(b.l for b in prior) and last.cvd_end > min(b.cvd_end for b in prior):
            return "BULLISH"
        return None

    def confirms(self, direction, bar: FlowBar, min_delta_pct=15.0):
        """Order-flow check for a breakout bar: delta in the trade's direction and no opposite divergence."""
        div = self.divergence()
        if direction == "LONG":
            ok = bar.delta_pct >= min_delta_pct and div != "BEARISH"
        else:
            ok = bar.delta_pct <= -min_delta_pct and div != "BULLISH"
        return ok, div

    def against(self, direction, bar: FlowBar, veto_delta_pct=15.0):
        """True when flow clearly opposes the trade (used as an optional veto)."""
        if direction == "LONG":
            return bar.delta_pct <= -veto_delta_pct or self.divergence() == "BEARISH"
        return bar.delta_pct >= veto_delta_pct or self.divergence() == "BULLISH"

    # ---------------------------------------------------------------- output
    def line(self, bar: FlowBar):
        bi, si = self.stacked_imbalances(bar)
        extra = []
        if bi:
            extra.append(f"buy imb {','.join(f'{p:.0f}' for p in bi)}")
        if si:
            extra.append(f"sell imb {','.join(f'{p:.0f}' for p in si)}")
        return (f"FLOW {bar.start} fut {bar.c:,.1f} vol {bar.vol:,.0f} delta {bar.delta:+,.0f} "
                f"({bar.delta_pct:+.0f}%) CVD {bar.cvd_end:+,.0f} POC {bar.poc or 0:,.0f}"
                + (" | " + "; ".join(extra) if extra else ""))

    def summary(self, n=10):
        """Compact view for Claude."""
        bars = self.bars[-n:]
        if not bars:
            return None
        avg = sum(b.vol for b in self.bars[-20:]) / min(len(self.bars), 20)
        last = bars[-1]
        bi, si = self.stacked_imbalances(last)
        return {
            "note": ("estimated from every WebSocket futures update (no exchange aggressor flag): use as "
                     "confirmation only" if last.source == "ws" else
                     "estimated from ~1-2s snapshots (no exchange aggressor flag): use as confirmation only"),
            "source": last.source,
            "order_book": self.book,
            "cvd": round(self.cvd),
            "last_bars": [{"t": b.start, "c": round(b.c, 1), "vol": round(b.vol), "delta": round(b.delta),
                           "delta_pct": round(b.delta_pct), "poc": b.poc} for b in bars],
            "last_bar_buy_imbalance_levels": bi, "last_bar_sell_imbalance_levels": si,
            "last_bar_absorption": self.absorption(last, avg),
            "cvd_price_divergence_10bars": self.divergence(),
            "session_poc_value_area": self.value_area(),
        }

    def _log(self, bar: FlowBar):
        if not self.log_path:
            return
        try:
            new = not os.path.exists(self.log_path)
            with_src = new or _has_source_col(self.log_path)   # files from older code keep their 14 columns
            os.makedirs(os.path.dirname(self.log_path) or ".", exist_ok=True)
            with open(self.log_path, "a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(FOOTPRINT_HEADER)
                row = [bar.start, bar.o, bar.h, bar.l, bar.c, round(bar.vol), round(bar.buy), round(bar.sell),
                       round(bar.delta), round(bar.delta_pct, 1), round(bar.cvd_end), bar.poc,
                       " ".join(f"{p:.0f}:{v[0]:.0f}/{v[1]:.0f}" for p, v in sorted(bar.levels.items())),
                       1 if bar.estimated else 0]
                w.writerow(row + ([bar.source] if with_src else []))
        except OSError:
            pass


FOOTPRINT_HEADER = ["bar", "open", "high", "low", "close", "volume", "buy_vol", "sell_vol", "delta",
                    "delta_pct", "cvd", "poc", "levels(price:buy/sell)", "estimated", "source"]


def _has_source_col(path):
    try:
        with open(path, newline="") as f:
            return "source" in (f.readline() or "")
    except OSError:
        return False


def estimate_from_candle(start, o, h, l, c, vol, prev_cvd=0.0, bucket=5.0) -> FlowBar:
    """Order flow for a minute the desk did not see (only its candle is known). Candles don't show the aggressor
    side, so this is an ESTIMATE: delta = volume x (2 x (close - low) / (high - low) - 1), 0 if high == low, and
    the whole volume sits in the close-price bucket. The bar is flagged estimated=True."""
    vol = float(vol or 0.0)
    delta = vol * (2 * (c - l) / (h - l) - 1) if h > l else 0.0
    buy, sell = (vol + delta) / 2, (vol - delta) / 2
    lvl = round(c / bucket) * bucket
    return FlowBar(start, o, h, l, c, buy=buy, sell=sell, levels={lvl: [buy, sell]} if vol else {},
                   cvd_end=prev_cvd + delta, estimated=True, source="estimated")


def load_footprint_csv(path) -> Dict[str, FlowBar]:
    """Bars saved by OrderFlow._log, keyed "HH:MM" (first copy wins). Older files have no "estimated" / "source"
    column (source then = "estimated" or "rest")."""
    out: Dict[str, FlowBar] = {}
    if not path or not os.path.exists(path):
        return out
    try:
        with open(path, newline="") as f:
            rows = csv.reader(f)
            next(rows, None)
            for r in rows:
                try:
                    if len(r) < 13 or r[0] in out:
                        continue
                    levels = {}
                    for cell in (r[12] or "").split():
                        p, bs = cell.split(":")
                        b, s = bs.split("/")
                        levels[float(p)] = [float(b), float(s)]
                    est = len(r) > 13 and r[13].strip() in ("1", "True", "true")
                    src = (r[14].strip() if len(r) > 14 else "") or ("estimated" if est else "rest")
                    out[r[0]] = FlowBar(r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]),
                                        buy=float(r[6]), sell=float(r[7]), levels=levels, cvd_end=float(r[10]),
                                        estimated=est, source=src)
                except (ValueError, IndexError):
                    continue
    except OSError:
        pass
    return out
