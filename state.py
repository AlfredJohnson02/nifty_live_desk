"""Publishes the assistant's live state to data/live_state.json for the dashboard (and the chat).

The collector (main.py live / sim / upstox-check) calls publish() after each poll. The dashboard only reads
this file, so any number of browser tabs can watch without extra API calls.
"""
import paths as P
import json
import os
import time
from datetime import datetime

import insights as I
from config import STRIKES_EACH_SIDE

STATE_PATH = P.data("live_state.json")


def build(strat, ev, cfg, source, alerter=None, prev_close=None):
    ch = strat.chain
    chk = I.checklist(strat, ev, cfg)
    cands = {s: I.rank_candidates(strat, ev, cfg, s) for s in ("CE", "PE")}
    fl = strat.flow
    bars = list(strat.fut.candles) + ([strat.fut.cur] if strat.fut.cur else [])
    flow_bars = (fl.bars[-400:] + ([fl.cur] if fl.cur else [])) if fl else []
    st = {
        "source": source,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "time_ist": ev["ts"].strftime("%Y-%m-%d %H:%M:%S"),
        "session_date": ev["ts"].strftime("%Y-%m-%d"),        # the India date of this session (never the PC clock)
        "spot": round(ev["spot"], 2), "fut": round(ev["fut"], 2),
        "vwap": round(strat.fut.vwap, 2) if strat.fut.vwap else None,
        "opening_range": [strat.or_low, strat.or_high],
        "fut_imbalance": round(strat.fut_imbalance, 2) if strat.fut_imbalance else None,
        "lot_size": cfg.lot_size,
        "context": I.context(ch, cfg, prev_close),
        # option chain tab: the wider display chain when the feed sends one (calculations above still use ch)
        "chain": I.chain_table(ev.get("chain_wide") or ch, cfg.strike_step, max(12, STRIKES_EACH_SIDE)),
        "checklist": chk,
        "candidates": cands,
        "suggestion": I.suggestion(strat, ev, cfg, chk, cands),
        "candles": [{"t": b.start, "o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": b.v, "pv": round(getattr(b, "pv", 0.0), 1)}
                    for b in bars],
        "flow": {
            "cvd": round(fl.cvd) if fl else None,
            "value_area": fl.value_area() if fl else None,
            "divergence": fl.divergence() if fl else None,
            "bars": flow_bar_rows(fl, flow_bars, ev["ts"].strftime("%Y-%m-%d")),
            "profile": {str(p): [round(v[0]), round(v[1])] for p, v in fl.session_profile().items()} if fl else {},
        },
        "open_trade": _trade(strat.open, ch, cfg) if strat.open else None,
        "trades": [_trade(t, ch, cfg) for t in strat.trades],
        "alerts": [{"time": ts.strftime("%H:%M:%S"), "kind": k, "text": s} for ts, k, s in (alerter.sent if alerter else [])][-30:],
        "claude": strat.last_view,
        "engine_a": engine_a(strat, cfg),
        "limits": {"max_trades": cfg.max_trades_per_day, "stop_after_losses": cfg.stop_after_losses,
                   "no_new_entries_after": cfg.no_new_entries_after, "square_off_at": cfg.square_off_at,
                   "trades_today": len(strat.trades), "losses": strat.losses},
    }
    return st


def flow_bar_rows(fl, flow_bars, day):
    """The order-flow bars as published in the state: d = the session's India date, f = the forming (current) bar."""
    return [{"t": b.start, "o": b.o, "h": b.h, "l": b.l, "c": b.c, "buy": round(b.buy), "sell": round(b.sell),
             "delta": round(b.delta), "delta_pct": round(b.delta_pct, 1),
             "cvd": round(b.cvd_end if b is not fl.cur else fl.cvd),
             "poc": b.poc, "est": bool(getattr(b, "estimated", False)), "d": day, "f": b is fl.cur,
             "levels": {str(p): [round(v[0]), round(v[1])] for p, v in b.levels.items()}}
            for b in flow_bars]


def _trade(t, chain, cfg):
    leg = chain.strikes.get(t.strike, {}).get(t.side) if chain else None
    now = (leg.bid or leg.ltp) if leg else None
    px = t.exit_price if t.exit_price is not None else now
    res = t.result(now) if hasattr(t, "result") else {}
    return {"symbol": t.symbol, "side": t.side, "strike": t.strike, "opened": t.opened_at.strftime("%H:%M"),
            "entry": t.entry, "sl": t.sl, "target": t.target, "status": t.status, "exit": t.exit_price,
            "price_now": now, "pnl_per_lot": round((px - t.entry) * cfg.lot_size) if px is not None else None,
            "reasons": t.reasons,
            # Engine A record keeping (sizing, rupee P&L, journal id): the Trades & Claude tab
            "id": getattr(t, "id", None), "origin": getattr(t, "origin", "LIVE"),
            "opened_s": t.opened_at.strftime("%H:%M:%S"),
            "closed": t.closed_at.strftime("%H:%M:%S") if getattr(t, "closed_at", None) else None,
            "direction": t.direction, "delta": t.delta, "iv": getattr(t, "iv", None),
            "initial_sl": getattr(t, "initial_sl", None), "sl_moves": list(getattr(t, "sl_moves", [])),
            "lots": getattr(t, "lots", 0), "qty": getattr(t, "qty", 0),
            "capital_used": getattr(t, "capital_used", 0.0), "size_flag": getattr(t, "size_flag", None),
            "gross": res.get("gross"), "charges": res.get("charges"), "net": res.get("net"),
            "r_multiple": res.get("r_multiple"), "return_on_capital": res.get("return_on_capital"),
            "max_premium": getattr(t, "max_premium", None), "min_premium": getattr(t, "min_premium", None),
            "premium_path": list(getattr(t, "premium_path", []))[-400:],
            "confirmations": getattr(t, "confirmations", None), "fut_entry": t.underlying_entry,
            "fut_exit": getattr(t, "fut_exit", None), "claude": dict(getattr(t, "claude", None) or {"verdict": "off"})}


def engine_a(strat, cfg):
    """Engine A extras for the Trades & Claude tab: recent events, sizing settings."""
    import strategy_sizing as SZ
    lo, hi = SZ.band(cfg)
    return {"events": list(getattr(strat, "events", []))[-60:],
            "sizing": {"capital_per_trade": cfg.capital_per_trade, "buffer_pct": cfg.capital_buffer_pct,
                       "band": [lo, hi], "allow_one_lot_over_cap": cfg.allow_one_lot_over_cap,
                       "lot_size": cfg.lot_size},
            "replaying": bool(getattr(strat, "replaying", False))}


def publish(state, path=STATE_PATH):
    """Write atomically (temp file + rename) so the dashboard never reads half a file."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, default=str)
    for _ in range(10):                      # Windows: the reader may hold the file for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05)


def load(path=STATE_PATH):
    for _ in range(5):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, PermissionError):
            time.sleep(0.1)
        except FileNotFoundError:
            return None
    return None
