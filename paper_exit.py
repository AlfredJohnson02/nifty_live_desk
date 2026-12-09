"""Manual exit of Trade Triggers PAPER trades: per-card "Exit trade" and the kill switch. Paper only: no orders.

  close_paper_trade(engine, snap, trade_id, price, reason)   THE shared exit: the engine's own close path
        (TriggerEngine._exit) -> exit_time, exit_premium / fill_exit, gross, charges, net, R, journal EXIT line; the
        trade leaves open_trades, so its SL / trailing / target logic stops. Already closed -> nothing.
  handle_exit(engine, snap, cmd)          the desk's handler for one desk_commands "exit" command: closes at the
                                          LIVE bid at execution (the card's "Now" price), never twice
  close_from_journal(journal, ...)        fallback when NO desk runs: the same close on the trade rebuilt from the
                                          journal; its EXIT line is what the next desk start restores
Reasons: "Manual exit" (a card), "Manual exit – kill switch" (Exit all).
"""
import dataclasses
from datetime import datetime
from typing import Optional

MANUAL = "Manual exit"
KILL = MANUAL + " – kill switch"


def is_manual(reason) -> bool:
    return str(reason or "").startswith(MANUAL)


def _now_ist() -> datetime:
    import feeds
    return feeds.now_ist().replace(tzinfo=None)


def _done(g, extra=None) -> dict:
    out = {"ok": True, "status": "exited", "id": g.id, "option": g.option, "exit_price": g.exit_premium,
           "fill": g.fill_exit, "net": g.net_pnl, "gross": g.gross_pnl, "reason": g.exit_reason,
           "exit_time": g.exit_time.isoformat(timespec="seconds") if g.exit_time else None}
    out.update(extra or {})
    return out


def close_paper_trade(engine, snap, trade_id: str, price: Optional[float], reason: str = MANUAL) -> dict:
    """Close one open (non-shadow) paper trade at `price` through engine._exit. Never raises.
    {"ok": bool, "status": "exited" / "already closed" / "no price" / "error", ...}"""
    g = next((x for x in engine.open_trades if x.id == trade_id and not x.shadow), None)
    if g is None:
        return {"ok": False, "status": "already closed", "id": trade_id,
                "msg": "not open any more: nothing done"}
    try:
        price = float(price)
    except (TypeError, ValueError):
        price = None
    if not price or price <= 0:
        return {"ok": False, "status": "no price", "id": trade_id, "option": g.option,
                "msg": "no live price for this strike: left open"}
    try:
        engine._exit(g, snap, snap.fut, reason, premium=price, est=False)
    except Exception as e:                        # the trade stays open
        import traceback
        traceback.print_exc()
        return {"ok": False, "status": "error", "id": trade_id, "option": g.option, "msg": f"exit failed: {e}"}
    return _done(g)


def handle_exit(engine, snap, cmd: dict, now: Optional[datetime] = None) -> Optional[dict]:
    """One "exit" command on the desk. None = not this engine's trade (left for another desk). Uses the live bid of
    the strike at execution (engine.option_bid on the latest snapshot = the card's "Now" price)."""
    tid = cmd["trade_id"]
    g = next((x for x in engine.signals if x.id == tid), None)
    if g is None:
        return None
    if g not in engine.open_trades or g.shadow:
        return {"ok": False, "status": "already closed", "id": tid, "option": g.option,
                "msg": f"closed earlier ({g.exit_reason or g.status}): nothing done"}
    bid, est = engine.option_bid(g, snap)
    at = dataclasses.replace(snap, now=now or _now_ist())
    res = close_paper_trade(engine, at, tid, bid, cmd.get("reason") or MANUAL)
    if res.get("ok"):
        res.update(shown=cmd.get("price"), estimated=bool(est))
    return res


def close_from_journal(journal: str, trade_id: str, price: Optional[float], reason: str = MANUAL,
                       now: Optional[datetime] = None, fut: Optional[float] = None, cfg=None) -> dict:
    """No desk running: close the paper trade in the journal itself (rebuilt from its latest record) at `price`
    (the last known "Now" premium). Same engine close path, same EXIT line; the next desk start restores it."""
    import history_store as HS
    import triggers as T
    now = now or _now_ist()
    recs = HS.final_states(HS.read_events(journal).get(now.strftime("%Y-%m-%d"), []))
    rec = next((r for r in recs if r.get("id") == trade_id), None)
    if rec is None:
        return {"ok": False, "status": "error", "id": trade_id, "msg": "not found in today's journal"}
    if rec.get("status") not in ("ACTIVE", "T1_HIT") or rec.get("shadow"):
        return {"ok": False, "status": "already closed", "id": trade_id, "option": rec.get("option"),
                "msg": f"closed earlier ({rec.get('exit_reason') or rec.get('status')}): nothing done"}
    g = T.Signal.from_json(rec)
    eng = T.TriggerEngine(cfg or T.TriggerConfig(), journal_path=journal)
    eng.session_key = rec.get("session") or "LIVE"
    eng.signals, eng.open_trades = [g], [g]
    snap = T.Snapshot(now=now, fut=fut if fut is not None else g.fut_entry, spot=(fut or g.fut_entry) - (g.basis or 0),
                      bars=[])
    res = close_paper_trade(eng, snap, trade_id, price, reason)
    if res.get("ok"):
        res["msg"] = "desk stopped: closed at the last known price"
    return res
