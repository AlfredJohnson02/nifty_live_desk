"""Trading rules: snapshot read-out (screenshots / one-off chain) and the live intraday strategy.

Rule set (options BUYER, intraday, 2-3 trades/day). A starting template to backtest, not a proven edge:
  1. Opening range = first 15 minutes of Nifty futures.
  2. Breakout of that range on a 1-min close is mandatory.
  3. Plus at least N confirmations: VWAP side, volume surge, OI shift near ATM, order-book imbalance.
  4. Buy the CE (long) or PE (short) with |delta| closest to 0.55 that passes the spread/OI filters.
  5. SL from the breakout candle, translated to premium via delta, clamped to 8-30% of premium.
     Target = 2R. At +1R move SL to entry, then trail under each completed 5-min candle low of the option.
  6. Max 3 trades, stop after 2 losses, 10-min cooldown, no entries after 14:45, square off 15:15.
     TESTING_MODE (config.py, default on): no trade/loss limits, no cooldown, entries until 15:00,
     square off 15:20.
  7. Paper sizing (strategy_sizing.py): lots for ~capital_per_trade; a trade whose single lot costs more than the
     band is skipped (unless allow_one_lot_over_cap). Every ENTRY / SL_MOVED / EXIT / SKIPPED / CLAUDE_VIEW is
     reported to `on_trade` (strategy_journal.py saves it) and kept in `events` for the page.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

import analytics as A
import strategy_sizing as SZ
from config import StrategyConfig
from orderflow import OrderFlow


@dataclass
class TradePlan:
    direction: str               # "LONG" (buy CE) or "SHORT" (buy PE)
    side: str                    # CE / PE
    strike: int
    symbol: str
    entry: float
    sl: float
    target: float
    underlying_entry: Optional[float] = None
    underlying_sl: Optional[float] = None
    delta: Optional[float] = None
    reasons: List[str] = field(default_factory=list)
    opened_at: Optional[datetime] = None
    status: str = "OPEN"         # OPEN / TARGET / STOPPED / SQUARED_OFF
    exit_price: Optional[float] = None
    breakeven_done: bool = False
    # ---- record keeping only (journal / page); never read by the trading rules ----
    id: Optional[str] = None                 # <date>_<HHMM>_<strike><side>
    origin: str = "LIVE"                     # LIVE (seen while the market was open) / REPLAY (rebuilt on a restart)
    lots: int = 0
    qty: int = 0
    capital_used: float = 0.0
    size_flag: Optional[str] = None
    initial_sl: Optional[float] = None
    sl_moves: list = field(default_factory=list)       # [{"time", "from", "to", "note"}]
    closed_at: Optional[datetime] = None
    fut_exit: Optional[float] = None
    iv: Optional[float] = None
    confirmations: Optional[int] = None
    max_premium: Optional[float] = None
    min_premium: Optional[float] = None
    premium_path: list = field(default_factory=list)   # [["HH:MM", last premium of that minute], ...]
    claude: dict = field(default_factory=lambda: {"verdict": "off"})

    @property
    def risk(self):
        return self.entry - self.sl

    def result(self, price=None):
        """Rupee P&L at the exit (or at `price` for an open trade), on the INITIAL risk for R."""
        risk = self.entry - (self.initial_sl if self.initial_sl is not None else self.sl)
        px = self.exit_price if self.exit_price is not None else price
        return SZ.pnl(self.entry, px, self.qty, self.capital_used, risk)

    def describe(self, lot_size: int) -> str:
        r = self.entry - self.sl
        return (f"BUY {self.symbol}  entry ~{self.entry:.2f} | SL {self.sl:.2f} (-{r:.2f}, {r / self.entry * 100:.0f}%) | "
                f"target {self.target:.2f} (+{self.target - self.entry:.2f}) | risk per lot Rs {r * lot_size:,.0f}")


def premium_levels(entry, delta, u_entry, u_stop, cfg: StrategyConfig):
    """Translate an underlying stop into an option-premium stop, clamped, and set the 2R target."""
    move = abs(u_entry - u_stop) * abs(delta or 0.5)
    sl = entry - move - 0.5                                   # small buffer for slippage
    sl = min(sl, entry * (1 - cfg.min_sl_pct))
    sl = max(sl, entry * (1 - cfg.max_sl_pct))
    target = entry + cfg.reward_risk * (entry - sl)
    return round(sl, 2), round(target, 2)


# =====================================================================================
# Snapshot read-out (used for screenshots or a single chain fetch)
# =====================================================================================

def snapshot_report(chain: A.Chain, cfg: StrategyConfig, prev_close=None, expiry_today=False,
                    kite_footer: Optional[dict] = None) -> str:
    step = cfg.strike_step
    spot = chain.spot
    L = []
    L.append(f"Spot: {spot:,.1f}"
             + (f"  | vs prev close {prev_close:,.2f}: {(spot / prev_close - 1) * 100:+.2f}%" if prev_close else ""))
    p, mp = A.pcr(chain), A.max_pain(chain)
    L.append(f"PCR (OI): {p:.2f}  | Max pain: {mp}  | ATM strike: {chain.atm(step)}")
    if kite_footer:
        L.append("Kite footer: " + ", ".join(f"{k} {v}" for k, v in kite_footer.items()))

    res = A.oi_walls(chain, "CE", 4)
    sup = A.oi_walls(chain, "PE", 4)
    L.append("Resistance (call OI walls): " + ", ".join(f"{k} ({v:,.0f})" for k, v in res))
    L.append("Support (put OI walls):     " + ", ".join(f"{k} ({v:,.0f})" for k, v in sup))

    shift = A.oi_shift_near_atm(chain, cfg.oi_strikes_each_side, step)
    if shift is not None:
        L.append(f"OI shift ATM+/-{cfg.oi_strikes_each_side} (put dOI - call dOI): {shift:+,.0f} -> "
                 + ("BULLISH (put writing / call covering)" if shift > 0 else "BEARISH (call writing / put covering)"))
    L.append("Writing near ATM:")
    for row in A.writing_profile(chain, step, cfg.oi_strikes_each_side):
        parts = [f"{s} {row[s][0]} {row[s][1]:+,.1f}" for s in ("CE", "PE") if s in row]
        L.append(f"   {row['strike']}: " + " | ".join(parts))

    # Bias score
    score = 0
    if p is not None:
        score += 1 if p > 1.1 else (-1 if p < 0.9 else 0)
    if shift is not None:
        score += 1 if shift > 0 else -1
    if mp is not None:
        score += 1 if spot < mp - step else (-1 if spot > mp + step else 0)
    bias = "BULLISH" if score >= 2 else "BEARISH" if score <= -2 else ("MILD BULLISH" if score == 1 else
                                                                        "MILD BEARISH" if score == -1 else "NEUTRAL")
    L.append(f"Option-chain bias: {bias} (score {score:+d})")

    # Nearest walls around spot
    res_above = sorted([k for k, _ in A.oi_walls(chain, "CE", 6) if k > spot])
    sup_below = sorted([k for k, _ in A.oi_walls(chain, "PE", 6) if k < spot], reverse=True)
    r1 = res_above[0] if res_above else chain.atm(step) + 2 * step
    s1 = sup_below[0] if sup_below else chain.atm(step) - 2 * step

    atm_ce = chain.strikes.get(chain.atm(step), {}).get("CE")
    warnings = []
    if expiry_today:
        warnings.append("EXPIRY DAY: premiums go to zero by 15:30; theta is brutal; keep size small.")
    if atm_ce and atm_ce.theta and atm_ce.ltp and abs(atm_ce.theta) > 0.5 * atm_ce.ltp:
        warnings.append(f"ATM theta {atm_ce.theta:.1f}/day vs premium {atm_ce.ltp:.1f}: time decay dominates.")
    if mp is not None and abs(spot - mp) <= step and expiry_today:
        warnings.append(f"Spot is at max pain {mp}: expiry-day pinning makes a range more likely.")

    L.append("")
    L.append(f"DECISION NOW: NO TRADE inside {s1}-{r1}. A snapshot has no volume, VWAP or order-book history, "
             "so the breakout confirmations cannot be checked.")
    L.append("Conditional setups (act only if the level breaks on a 1-min close with volume):")

    # Short setup: break below support s1
    pe_k = s1                                      # strike at the broken level is ~ATM once it breaks
    pe_leg = chain.strikes.get(pe_k, {}).get("PE")
    if pe_leg and pe_leg.ltp:
        est = pe_leg.ltp + abs(pe_leg.delta or 0.4) * max(0, spot - s1)       # premium when spot reaches s1
        sl, tgt = premium_levels(est, 0.5, s1, s1 + step, cfg)
        L.append(f"  BEARISH: Nifty closes below {s1} -> BUY {pe_k} PE, est. entry ~{est:.0f}, "
                 f"SL {sl:.0f} or Nifty back above {s1 + step}, target {tgt:.0f}, then trail.")
    ce_k = r1
    ce_leg = chain.strikes.get(ce_k, {}).get("CE")
    if ce_leg and ce_leg.ltp:
        est = ce_leg.ltp + abs(ce_leg.delta or 0.3) * max(0, r1 - spot)
        sl, tgt = premium_levels(est, 0.5, r1, r1 - step, cfg)
        L.append(f"  BULLISH: Nifty closes above {r1} and call OI there falls -> BUY {ce_k} CE, est. entry ~{est:.0f}, "
                 f"SL {sl:.0f} or Nifty back below {r1 - step}, target {tgt:.0f}, then trail.")
    if warnings:
        L.append("")
        L.append("Warnings:")
        L += [f"  - {w}" for w in warnings]
    L.append("")
    L.append("Estimated entries assume delta stays constant; real premiums will differ. Not financial advice.")
    return "\n".join(L)


# =====================================================================================
# Live strategy
# =====================================================================================

def _hm(ts: datetime) -> str:
    return ts.strftime("%H:%M")


def trade_id(ts: datetime, strike, side) -> str:
    """Stable id of a trade (or skipped signal): <date>_<HHMM>_<strike><side>, e.g. 2026-12-04_1012_26100CE."""
    return f"{ts:%Y-%m-%d}_{ts:%H%M}_{strike or ''}{side or ''}"


def _iv_pct(iv):
    return None if iv is None else round(iv * 100 if iv < 3 else iv, 2)


class LiveStrategy:
    def __init__(self, cfg: StrategyConfig, alert, symbol_fmt=lambda k, s: f"NIFTY {k} {s}",
                 analyst=None, review_every_min=15, flow_log=False):
        self.cfg = cfg
        self.flow = OrderFlow(cfg.flow_bucket_points) if cfg.use_orderflow else None
        self.flow_log = flow_log
        self.flow_bar = None
        self.last_view = None
        self.analyst = analyst                 # ClaudeAnalyst or None (rules only)
        self.review_every_min = review_every_min
        self.last_review = None
        self.ev = None
        self.alert = alert
        self.symbol_fmt = symbol_fmt
        self.fut = A.CandleBuilder(1)
        self.or_high = self.or_low = None
        self.trades: List[TradePlan] = []
        self.open: Optional[TradePlan] = None
        self.opt_bars: Optional[A.CandleBuilder] = None
        self.last_exit: Optional[datetime] = None
        self.losses = 0
        self.chain: Optional[A.Chain] = None
        self.fut_imbalance = None
        self.replaying = False                 # True during a catch-up replay: no Claude calls (alerter is muted too)
        self.on_trade = None                   # callback(kind, plan, ts, origin, **extra): the journal
        self.entry_gate = None                 # callback(ts) -> True = new entries blocked (kill switch, trade_block.py)
        self.events = []                       # the session's events for the page (newest last)

    # ---- catch-up: one whole CLOSED minute at a time (restored or backfilled), same logic as on_event ----
    def replay_bar(self, ev, candle: A.Candle, flow_bar=None):
        """ev = event at the candle's CLOSE time; candle = the closed 1-min futures candle (with pv for VWAP);
        flow_bar = its order-flow bar (saved, simulated or estimated). Mirrors on_event when a minute closes."""
        ts = ev["ts"]
        self.ev = ev
        self.chain = ev.get("chain") or self.chain
        if self.fut.cur is not None:                 # a partly built minute (should not happen during catch-up)
            self.fut.candles.append(self.fut.cur)
            self.fut.cur = None
        self.fut.candles.append(candle)
        self.fut.pv += candle.pv
        self.fut.vol += candle.v
        if self.flow and flow_bar is not None:
            self.flow.cur = None
            self.flow.bars.append(flow_bar)
            self.flow.cvd = flow_bar.cvd_end
            self.flow.prev_px = candle.c
            self.flow_bar = flow_bar
        if self.open and self.chain:
            self._manage(ts)
        self._on_bar(ts, candle)

    # ---- called on every event ----
    def on_event(self, ev):
        ts = ev["ts"]
        self.ev = ev
        self.chain = ev["chain"]
        if ev.get("fut_buy_qty") and ev.get("fut_sell_qty"):
            self.fut_imbalance = ev["fut_buy_qty"] / ev["fut_sell_qty"]
        closed = self.fut.add(ts, ev["fut"], ev.get("fut_vol", 0.0))
        if self.flow:
            if self.flow_log and not self.flow.log_path:
                prefix = self.flow_log if isinstance(self.flow_log, str) else "footprint"
                self.flow.log_path = f"data/{prefix}_{ts:%Y-%m-%d}.csv"
            fb = self.flow.on_event(ts, ev["fut"], ev.get("fut_vol", 0.0), ev.get("fut_bid"), ev.get("fut_ask"))
            if fb:
                self.flow_bar = fb
                if self.flow_log is True and self.cfg.flow_print:
                    print(self.flow.line(fb))
        if self.open:
            self._manage(ts)
        if closed:
            self._on_bar(ts, closed)

    # ---- 1-minute bar logic ----
    def _on_bar(self, ts, bar):
        bars = self.fut.candles
        session_start = 9 * 60 + 15
        bar_min = int(bar.start[:2]) * 60 + int(bar.start[3:])
        if bar_min < session_start + self.cfg.opening_range_minutes:
            self.or_high = max(self.or_high or bar.h, bar.h)
            self.or_low = min(self.or_low or bar.l, bar.l)
            return
        if not self._can_enter(ts):
            return

        direction = "LONG" if bar.c > self.or_high else "SHORT" if bar.c < self.or_low else None
        if not direction:
            self._maybe_review(ts)
            return
        # Re-entry guard: after a trade, need a fresh break beyond the previous bar
        prev = bars[-2] if len(bars) >= 2 else None
        if prev and ((direction == "LONG" and prev.c > self.or_high) or (direction == "SHORT" and prev.c < self.or_low)):
            return

        reasons, ok = [f"1-min close {bar.c:,.1f} broke opening range {'high' if direction == 'LONG' else 'low'} "
                       f"{self.or_high if direction == 'LONG' else self.or_low:,.1f}"], 0
        vwap = self.fut.vwap
        if vwap and ((direction == "LONG" and bar.c > vwap) or (direction == "SHORT" and bar.c < vwap)):
            ok += 1; reasons.append(f"price {'above' if direction == 'LONG' else 'below'} VWAP {vwap:,.1f}")
        look = bars[-self.cfg.volume_lookback_bars - 1:-1]
        if look:
            avg = sum(b.v for b in look) / len(look)
            if avg and bar.v >= self.cfg.volume_multiple * avg:
                ok += 1; reasons.append(f"volume {bar.v / avg:.1f}x average")
        shift = A.oi_shift_near_atm(self.chain, self.cfg.oi_strikes_each_side, self.cfg.strike_step)
        if shift is not None and ((direction == "LONG" and shift > self.cfg.oi_shift_min_contracts) or
                                  (direction == "SHORT" and shift < -self.cfg.oi_shift_min_contracts)):
            ok += 1; reasons.append(f"OI shift near ATM {shift:+,.0f} ({'put writing' if shift > 0 else 'call writing'})")
        imb = self.fut_imbalance
        if imb and ((direction == "LONG" and imb >= self.cfg.imbalance_ratio) or
                    (direction == "SHORT" and imb <= 1 / self.cfg.imbalance_ratio)):
            ok += 1; reasons.append(f"order book buy/sell qty {imb:.2f}")
        fb = self.flow_bar if (self.flow_bar and self.flow_bar.start == bar.start) else None
        if self.flow and fb and fb.vol:
            if self.cfg.flow_veto and self.flow.against(direction, fb):
                print(f"[{ts:%H:%M}] {direction} breakout skipped: order flow against it "
                      f"(delta {fb.delta_pct:+.0f}%, divergence {self.flow.divergence()})")
                self._skipped(ts, "CE" if direction == "LONG" else "PE", None,
                              f"order flow against the breakout (delta {fb.delta_pct:+.0f}%)", reasons)
                return
            f_ok, div = self.flow.confirms(direction, fb, self.cfg.flow_min_delta_pct)
            if f_ok:
                ok += 1; reasons.append(f"order flow: breakout-bar delta {fb.delta_pct:+.0f}%, CVD {self.flow.cvd:+,.0f}")
            elif div:
                reasons.append(f"warning: CVD divergence {div}")
        if ok < self.cfg.min_confirmations:
            self._maybe_review(ts)
            return

        side = "CE" if direction == "LONG" else "PE"
        k, leg = A.pick_option(self.chain, side, self.cfg.target_delta, self.cfg.max_spread_pct, self.cfg.min_oi)
        if leg is None:
            self._skipped(ts, side, None, "no option passed the delta / spread / OI filters", reasons, ok)
            return
        entry = leg.ask or leg.ltp
        u_stop = bar.l if direction == "LONG" else bar.h
        sl, tgt = premium_levels(entry, leg.delta, bar.c, u_stop, self.cfg)
        reasons.append(f"{k} {side}: delta {leg.delta:+.2f}, IV {leg.iv * 100 if leg.iv and leg.iv < 3 else leg.iv:.1f}%, "
                       f"spread {leg.spread_pct or 0:.2f}%")
        plan = TradePlan(direction, side, k, self.symbol_fmt(k, side), round(entry, 2), sl, tgt,
                         bar.c, u_stop, leg.delta, reasons, ts)
        plan.iv, plan.confirmations = _iv_pct(leg.iv), ok
        if self.analyst and not self.replaying:            # Claude confirms, adjusts or vetoes the rule signal
            rule_plan = plan
            plan = self._ask_claude(ts, "rules engine signal", plan)
            if plan is None:
                v = self.last_view or {}
                self._skipped(ts, side, k, f"Claude vetoed: {v.get('verdict') or 'no view'}", rule_plan.reasons, ok,
                              claude={"verdict": "vetoed", "reasoning": v.get("reasoning"),
                                      "confidence": v.get("confidence")})
                return
        if not self._size(plan, ts):
            return
        self._open(plan, ts)

    # ---- helpers ----
    def _can_enter(self, ts):
        if self.open or self.or_high is None:
            return False
        if self.cfg.max_trades_per_day is not None and len(self.trades) >= self.cfg.max_trades_per_day:
            return False
        if self.cfg.stop_after_losses is not None and self.losses >= self.cfg.stop_after_losses:
            return False
        if _hm(ts) >= self.cfg.no_new_entries_after:
            return False
        if self.last_exit and (ts - self.last_exit).total_seconds() < self.cfg.cooldown_minutes * 60:
            return False
        return True

    def _open(self, plan, ts):
        if self.entry_gate is not None and self.entry_gate(ts):     # "Block further trades today": not taken
            self._skipped(ts, plan.side, plan.strike, "Blocked – not taken", plan.reasons, plan.confirmations,
                          plan.claude)
            return
        plan.id = trade_id(ts, plan.strike, plan.side)
        plan.origin = "REPLAY" if self.replaying else "LIVE"
        plan.initial_sl = plan.sl
        plan.max_premium = plan.min_premium = plan.entry
        plan.premium_path = [[_hm(ts), plan.entry]]
        self.open, self.opt_bars = plan, A.CandleBuilder(self.cfg.trail_bar_minutes)
        self.trades.append(plan)
        self.alert("ENTRY", plan, ts)
        self._emit("ENTRY", plan, ts)

    # ---- record keeping (journal / page): never changes a trading decision ----
    def _emit(self, kind, plan, ts, **extra):
        origin = "REPLAY" if self.replaying else "LIVE"
        ev = {"kind": kind, "time": ts.strftime("%H:%M:%S"), "origin": origin,
              "id": plan.id if plan is not None else extra.get("id"),
              "symbol": plan.symbol if plan is not None else extra.get("symbol"), "note": extra.get("note", "")}
        if plan is not None and kind == "EXIT":
            ev.update(status=plan.status, net=plan.result()["net"])
        self.events.append(ev)
        del self.events[:-200]
        if self.on_trade is not None:
            try:
                self.on_trade(kind, plan, ts, origin, **extra)
            except Exception as e:                       # saving must never stop the engine
                print(f"[{ts:%H:%M}] journal error: {e}")

    def _skipped(self, ts, side, strike, reason, reasons=None, confirmations=None, claude=None):
        sym = self.symbol_fmt(strike, side) if strike else f"NIFTY {side}"
        self._emit("SKIPPED", None, ts, id=trade_id(ts, strike, side), symbol=sym, strike=strike, side=side,
                   note=reason, reason=reason, reasons=list(reasons or []), confirmations=confirmations,
                   claude=claude or {"verdict": "off"}, fut=self.ev.get("fut") if self.ev else None)

    def _size(self, plan, ts):
        """Paper sizing. False (trade skipped, SKIPPED recorded) when one lot costs more than the band allows."""
        z = SZ.size(plan.entry, self.cfg)
        if not z["lots"]:
            self._skipped(ts, plan.side, plan.strike, z["skip_reason"], plan.reasons, plan.confirmations, plan.claude)
            return False
        plan.lots, plan.qty, plan.capital_used, plan.size_flag = z["lots"], z["qty"], z["capital_used"], z["flag"]
        return True

    def _maybe_review(self, ts):
        """Every N minutes while flat, let Claude scan for a setup the rules missed."""
        if not self.analyst or not self.review_every_min or self.replaying:
            return
        if self.entry_gate is not None and self.entry_gate(ts):     # blocked: no new trade could open anyway
            return
        if self.last_review and (ts - self.last_review).total_seconds() < self.review_every_min * 60:
            return
        plan = self._ask_claude(ts, "periodic review (no rule signal)", None)
        if plan and self._size(plan, ts):
            self._open(plan, ts)

    def _ask_claude(self, ts, reason, rule_plan):
        from claude_analyst import market_summary, validate
        self.last_review = ts
        view = self.analyst.ask(market_summary(self, self.ev, reason, rule_plan, self.cfg))
        if view.get("error"):                              # Claude not reachable: fall back to the rules alone
            print(f"[{ts:%H:%M}] Claude unavailable ({view.get('reasoning', '')[:80]}) -> "
                  + ("using the rules signal" if rule_plan else "skipping review"))
            if rule_plan:
                rule_plan.reasons.append("Claude unavailable: rules-only signal")
                rule_plan.claude = {"verdict": "unavailable", "reasoning": str(view.get("reasoning", ""))[:300]}
            return rule_plan
        ok, why = validate(view, self.chain, self.cfg)
        self.last_view = dict(view, time=ts.strftime("%H:%M:%S"), why_asked=reason, accepted=ok, verdict=why)
        print(f"[{ts:%H:%M}] Claude ({reason}): {view.get('action')} {view.get('strike') or ''} "
              f"{view.get('side') or ''} conf {view.get('confidence')} -> {'ACCEPTED' if ok else 'not taken: ' + why}"
              f" | {view.get('reasoning', '')}")
        self._emit("CLAUDE_VIEW", None, ts, id=f"{ts:%Y-%m-%d}_{ts:%H%M}_CLAUDE", symbol="Claude",
                   note=f"{view.get('action')} {view.get('strike') or ''} {view.get('side') or ''}".strip(),
                   view=self.last_view)
        if not ok:
            return None
        side, k = view["side"], int(view["strike"])
        leg = self.chain.strikes[k][side]
        direction = "LONG" if side == "CE" else "SHORT"
        reasons = [f"Claude ({view.get('confidence')}): {view.get('reasoning', '')}",
                   f"Trigger: {view.get('trigger', '-')}", f"Risks: {view.get('risks', '-')}"]
        if rule_plan:
            reasons += rule_plan.reasons
        plan = TradePlan(direction, side, k, self.symbol_fmt(k, side), round(float(view["entry"]), 2),
                         round(float(view["sl"]), 2), round(float(view["target"]), 2),
                         self.ev["fut"], None, leg.delta, reasons, ts)
        plan.iv = _iv_pct(leg.iv)
        plan.confirmations = rule_plan.confirmations if rule_plan else None
        plan.claude = {"verdict": "accepted", "confidence": view.get("confidence"),
                       "reasoning": view.get("reasoning", ""), "source": "rule signal" if rule_plan else "review"}
        return plan

    # ---- trade management on every event ----
    def _manage(self, ts):
        p = self.open
        leg = self.chain.strikes.get(p.strike, {}).get(p.side)
        if not leg or leg.ltp is None:
            return
        px = leg.bid or leg.ltp                      # exit at the bid
        self._track(p, ts, leg.ltp)
        closed5 = self.opt_bars.add(ts, leg.ltp)
        if not p.breakeven_done and leg.ltp >= p.entry + self.cfg.breakeven_at_r * p.risk:
            old = p.sl
            p.sl, p.breakeven_done = p.entry, True
            note = f"+{self.cfg.breakeven_at_r:.0f}R reached: stop moved to entry {p.entry:.2f}"
            self.alert("SL_MOVED", p, ts, note=note)
            self._sl_moved(p, ts, old, note)
        elif p.breakeven_done and closed5 and closed5.l > p.sl:
            old, p.sl = p.sl, round(closed5.l, 2)
            note = f"trailing stop {old:.2f} -> {p.sl:.2f} (5-min low)"
            self.alert("SL_MOVED", p, ts, note=note)
            self._sl_moved(p, ts, old, note)
        reason = None
        if px <= p.sl:
            reason = "STOPPED"
        elif px >= p.target:
            reason = "TARGET"
        elif _hm(ts) >= self.cfg.square_off_at:
            reason = "SQUARED_OFF"
        if reason:
            p.status, p.exit_price = reason, round(px, 2)
            if p.exit_price < p.entry:
                self.losses += 1
            self.open, self.last_exit = None, ts
            p.closed_at, p.fut_exit = ts, (self.ev or {}).get("fut")
            self.alert("EXIT", p, ts)
            self._emit("EXIT", p, ts)

    @staticmethod
    def _track(p, ts, ltp):
        """Best / worst premium since entry and one premium point per minute (for the page)."""
        p.max_premium = ltp if p.max_premium is None else max(p.max_premium, ltp)
        p.min_premium = ltp if p.min_premium is None else min(p.min_premium, ltp)
        m = _hm(ts)
        if p.premium_path and p.premium_path[-1][0] == m:
            p.premium_path[-1][1] = ltp
        else:
            p.premium_path.append([m, ltp])

    def _sl_moved(self, p, ts, old, note):
        p.sl_moves.append({"time": ts.strftime("%H:%M:%S"), "from": old, "to": p.sl, "note": note})
        self._emit("SL_MOVED", p, ts, note=note)

    def summary(self, lot_size):
        rows, total = [], 0.0
        for t in self.trades:
            pnl = ((t.exit_price or t.entry) - t.entry) * lot_size
            total += pnl
            rows.append(f"{t.opened_at:%H:%M} {t.symbol:<18} entry {t.entry:7.2f} exit {t.exit_price or 0:7.2f} "
                        f"{t.status:<11} P&L/lot Rs {pnl:+,.0f}")
        rows.append(f"Trades {len(self.trades)} | total P&L per lot Rs {total:+,.0f} (before charges)")
        return "\n".join(rows)
