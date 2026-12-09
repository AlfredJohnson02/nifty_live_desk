"""Live analysis for the dashboard: option-chain table, market context, entry checklist, ranked option
candidates and the current suggestion. Pure functions over the strategy's live objects; no API calls.

Everything here is a rule-based reading of the data, not financial advice.
"""
import analytics as A
from strategy import premium_levels


def _r(x, n=2):
    return None if x is None else round(float(x), n)


def iv_pct(iv):
    if iv is None:
        return None
    return round(iv * 100, 1) if iv < 3 else round(iv, 1)


# ----------------------------------------------------------------------------- option chain
def chain_table(chain: A.Chain, step=50, each_side=10):
    atm = chain.atm(step)
    rows = []
    for k in sorted(chain.strikes):
        if abs(k - atm) > each_side * step:
            continue
        row = {"strike": k, "atm": k == atm}
        for s in ("CE", "PE"):
            l = chain.strikes[k].get(s)
            if not l:
                continue
            row[s] = {"ltp": _r(l.ltp), "bid": _r(l.bid), "ask": _r(l.ask), "oi": l.oi, "doi": l.doi,
                      "volume": l.volume, "iv": iv_pct(l.iv), "delta": _r(l.delta, 3), "gamma": _r(l.gamma, 5),
                      "theta": _r(l.theta), "vega": _r(l.vega), "spread_pct": _r(l.spread_pct),
                      "buy_qty": l.buy_qty, "sell_qty": l.sell_qty,
                      "prev_close": _r(getattr(l, "prev_close", None)),
                      "chg": _r(l.ltp - l.prev_close) if l.ltp is not None and getattr(l, "prev_close", None) else None}
        rows.append(row)
    return rows


def context(chain: A.Chain, cfg, prev_close=None):
    step = cfg.strike_step
    spot = chain.spot
    atm = chain.atm(step)
    p, mp = A.pcr(chain), A.max_pain(chain)
    shift = A.oi_shift_near_atm(chain, cfg.oi_strikes_each_side, step)
    score = 0
    if p is not None:
        score += 1 if p > 1.1 else (-1 if p < 0.9 else 0)
    if shift is not None:
        score += 1 if shift > 0 else -1
    if mp is not None:
        score += 1 if spot < mp - step else (-1 if spot > mp + step else 0)
    bias = ("BULLISH" if score >= 2 else "BEARISH" if score <= -2 else
            "MILD BULLISH" if score == 1 else "MILD BEARISH" if score == -1 else "NEUTRAL")
    legs = chain.strikes.get(atm, {})
    ce, pe = legs.get("CE"), legs.get("PE")
    straddle = (ce.ltp + pe.ltp) if ce and pe and ce.ltp and pe.ltp else None
    atm_iv = None
    if ce and pe and ce.iv and pe.iv:
        atm_iv = (iv_pct(ce.iv) + iv_pct(pe.iv)) / 2
    res = sorted([k for k, _ in A.oi_walls(chain, "CE", 6) if k > spot])
    sup = sorted([k for k, _ in A.oi_walls(chain, "PE", 6) if k < spot], reverse=True)
    return {"spot": _r(spot), "atm": atm, "pcr": _r(p), "max_pain": mp, "oi_shift_atm": shift,
            "bias": bias, "bias_score": score, "atm_straddle": _r(straddle), "atm_iv": _r(atm_iv, 1),
            "expected_move_pts": _r(straddle * 0.8) if straddle else None,   # ~1 s.d. move to expiry
            "call_walls": A.oi_walls(chain, "CE", 5), "put_walls": A.oi_walls(chain, "PE", 5),
            "resistance": res[0] if res else None, "support": sup[0] if sup else None,
            "writing": A.writing_profile(chain, step, cfg.oi_strikes_each_side),
            "vs_prev_close_pct": _r((spot / prev_close - 1) * 100) if prev_close else None}


# ----------------------------------------------------------------------------- checklist
def checklist(strat, ev, cfg):
    """Which entry confirmations are true right now, for a LONG (buy CE) and a SHORT (buy PE)."""
    fut = ev["fut"]
    bars = strat.fut.candles
    last = bars[-1] if bars else None
    vwap = strat.fut.vwap
    orh, orl = strat.or_high, strat.or_low
    out = {"LONG": [], "SHORT": []}

    def add(name, long_ok, short_ok, detail):
        out["LONG"].append({"check": name, "ok": bool(long_ok), "detail": detail})
        out["SHORT"].append({"check": name, "ok": bool(short_ok), "detail": detail})

    if orh is None:
        add("Opening-range breakout (required)", False, False, "opening range still forming (09:15-09:30)")
    else:
        ref = last.c if last else fut
        add("Opening-range breakout (required)", ref > orh, ref < orl,
            f"last 1-min close {ref:,.1f} vs range {orl:,.1f}-{orh:,.1f}")
    add("VWAP side", vwap and fut > vwap, vwap and fut < vwap,
        f"futures {fut:,.1f} vs VWAP {vwap:,.1f}" if vwap else "VWAP not ready")
    look = bars[-cfg.volume_lookback_bars - 1:-1]
    if last and look:
        avg = sum(b.v for b in look) / len(look)
        surge = avg and last.v >= cfg.volume_multiple * avg
        add("Volume surge", surge, surge, f"last bar {last.v / avg:.1f}x average" if avg else "no volume yet")
    else:
        add("Volume surge", False, False, "not enough bars")
    shift = A.oi_shift_near_atm(strat.chain, cfg.oi_strikes_each_side, cfg.strike_step)
    add("OI shift near ATM", shift is not None and shift > cfg.oi_shift_min_contracts,
        shift is not None and shift < -cfg.oi_shift_min_contracts,
        f"put dOI - call dOI {shift:+,.0f}" if shift is not None else "no OI change data")
    imb = strat.fut_imbalance
    add("Order-book imbalance", imb and imb >= cfg.imbalance_ratio, imb and imb <= 1 / cfg.imbalance_ratio,
        f"futures buy/sell qty {imb:.2f}" if imb else "no depth data")
    fl = strat.flow
    fb = fl.bars[-1] if fl and fl.bars else None
    if fb and fb.vol:
        div = fl.divergence()
        add("Order flow (delta, no divergence)", fb.delta_pct >= cfg.flow_min_delta_pct and div != "BEARISH",
            fb.delta_pct <= -cfg.flow_min_delta_pct and div != "BULLISH",
            f"last bar delta {fb.delta_pct:+.0f}%, CVD {fl.cvd:+,.0f}" + (f", divergence {div}" if div else ""))
    else:
        add("Order flow (delta, no divergence)", False, False, "no order-flow bars yet")
    va = fl.value_area() if fl else None
    if va:
        add("Price vs session POC / value area", fut > va["poc"], fut < va["poc"],
            f"POC {va['poc']:,.0f}, value area {va['val']:,.0f}-{va['vah']:,.0f}"
            + (" (above value)" if fut > va["vah"] else " (below value)" if fut < va["val"] else " (inside value)"))
    else:
        add("Price vs session POC / value area", False, False, "no volume profile yet")
    for side in ("LONG", "SHORT"):
        out[side + "_score"] = sum(c["ok"] for c in out[side][1:])
        out[side + "_breakout"] = out[side][0]["ok"]
    return out


# ----------------------------------------------------------------------------- candidates
def rank_candidates(strat, ev, cfg, side, n=3):
    """Score the options a buyer could use for this side. Lower score = better.
    Delta near the target (ATM/1 ITM), tight spread, deep OI, low theta cost, IV not far above ATM IV."""
    chain = strat.chain
    atm = chain.atm(cfg.strike_step)
    atm_leg = chain.strikes.get(atm, {}).get(side)
    atm_iv = iv_pct(atm_leg.iv) if atm_leg and atm_leg.iv else None
    bars = strat.fut.candles
    last = bars[-1] if bars else None
    fut = ev["fut"]
    u_stop = (last.l if side == "CE" else last.h) if last else (fut - 20 if side == "CE" else fut + 20)
    if abs(fut - u_stop) < 10:                                   # minimum 10-point structural stop
        u_stop = fut - 10 if side == "CE" else fut + 10
    rows = []
    for k, legs in chain.strikes.items():
        l = legs.get(side)
        if not l or l.ltp is None or l.delta is None or l.ltp < 2:
            continue
        if abs(k - atm) > 6 * cfg.strike_step:
            continue
        d = abs(l.delta)
        spread = l.spread_pct if l.spread_pct is not None else 0.5
        theta_cost = abs(l.theta) / l.ltp * 100 if l.theta and l.ltp else 0      # % of premium per day
        iv_gap = (iv_pct(l.iv) - atm_iv) if l.iv and atm_iv else 0
        liquid = l.oi is None or l.oi >= cfg.min_oi
        score = (abs(d - cfg.target_delta) * 10 + max(0, spread - 0.3) * 2 + theta_cost * 0.05
                 + max(0, iv_gap) * 0.1 + (0 if liquid else 3))
        entry = l.ask or l.ltp
        sl, tgt = premium_levels(entry, l.delta, fut, u_stop, cfg)
        rows.append({"strike": k, "side": side, "symbol": f"NIFTY {k} {side}", "ltp": _r(l.ltp),
                     "entry": _r(entry), "sl": sl, "target": tgt, "delta": _r(l.delta, 2), "iv": iv_pct(l.iv),
                     "theta": _r(l.theta), "theta_pct_day": _r(theta_cost, 1), "spread_pct": _r(spread),
                     "oi": l.oi, "liquid": liquid, "score": round(score, 2),
                     "risk_per_lot": round((entry - sl) * cfg.lot_size)})
    rows.sort(key=lambda r: r["score"])
    return rows[:n]


def suggestion(strat, ev, cfg, chk, cands):
    """One headline: BUY CE/PE (rules would enter), WATCH CE/PE (leaning, waiting for breakout), or WAIT."""
    if strat.open:
        p = strat.open
        return {"action": "IN TRADE", "side": p.side, "symbol": p.symbol, "entry": p.entry, "sl": p.sl,
                "target": p.target, "reasons": p.reasons[:6]}
    ls, ss = chk["LONG_score"], chk["SHORT_score"]
    side, score, brk = ("CE", ls, chk["LONG_breakout"]) if ls >= ss else ("PE", ss, chk["SHORT_breakout"])
    if ls == ss and not (chk["LONG_breakout"] or chk["SHORT_breakout"]):
        return {"action": "WAIT", "reasons": ["Signals are balanced; no side has the edge."]}
    if not strat._can_enter(ev["ts"]) and strat.or_high is not None:
        why = ("daily limits reached" if (cfg.max_trades_per_day is not None and len(strat.trades) >= cfg.max_trades_per_day) or
               (cfg.stop_after_losses is not None and strat.losses >= cfg.stop_after_losses)
               else "outside entry window / cooldown")
        return {"action": "WAIT", "reasons": [f"No new entries: {why}."]}
    best = cands.get(side, [None])[0] if cands.get(side) else None
    direction = "LONG" if side == "CE" else "SHORT"
    passed = [c["check"] for c in chk[direction] if c["ok"]]
    if brk and score >= cfg.min_confirmations and best:
        action = f"BUY {side}"
    elif score >= max(2, cfg.min_confirmations):
        action = f"WATCH {side}"
    else:
        return {"action": "WAIT", "reasons": [f"Only {score} of 6 confirmations for {direction}; need a breakout "
                                              f"plus {cfg.min_confirmations}."]}
    out = {"action": action, "side": side, "confirmations": score, "breakout": brk, "reasons": passed}
    if best:
        out.update({k: best[k] for k in ("symbol", "strike", "entry", "sl", "target", "risk_per_lot", "delta")})
    if action.startswith("WATCH"):
        lvl = strat.or_high if side == "CE" else strat.or_low
        if lvl:
            out["trigger"] = f"1-min close {'above' if side == 'CE' else 'below'} {lvl:,.1f} (opening range)"
    return out
