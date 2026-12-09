"""Engine A journal: every paper trade of the "Trades & Claude" engine (strategy.LiveStrategy), saved as it happens.

    data/strategy_journal.jsonl        Upstox (session "LIVE")
    data/strategy_journal_SIM.jsonl    Simulator (session "SIM-<seed>")       never mixed: see _check_file

One JSON line per event: ENTRY, SL_MOVED, EXIT, SKIPPED (with the reason) and CLAUDE_VIEW. ENTRY / SL_MOVED / EXIT
carry the full trade (so the last line of a trade is its final state). Every line has a stable trade id
(<date>_<HHMM>_<strike><side>), the session, and an origin:
    LIVE    seen while the market was open
    REPLAY  rebuilt by the catch-up replay after a (re)start (no Claude, no alerts)

LIVE RECORDS WIN. Replays skip Claude, so a replayed day can differ from what was seen live:
  * a replayed ENTRY / SKIPPED is written only for a minute with no LIVE record (and once: no duplicates);
  * a replayed trade whose minute already has a different LIVE record is a "phantom": none of its events are written
    (nor the live events that follow it after the replay);
  * a replayed SL_MOVED / EXIT of a trade that has LIVE events is written only if it is later than its last LIVE
    event and the trade has no LIVE EXIT (the part of a live trade that happened while the desk was down).
Nothing is written for a day before the history start date (paths.before_start / data/history_start.json).
"""
import json
import os
import threading
from datetime import datetime

import paths as P

FILES = {"LIVE": "strategy_journal.jsonl", "SIM": "strategy_journal_SIM.jsonl"}
TRADE_EVENTS = ("ENTRY", "SL_MOVED", "EXIT")


def journal_path(data_dir, source="LIVE"):
    return os.path.join(data_dir, FILES[source])


def source_of(path):
    return "SIM" if "_SIM" in os.path.basename(path or "") else "LIVE"


def _r(x, d=2):
    return None if x is None else round(float(x), d)


def trade_record(kind, plan, ts, origin, session, note=""):
    """A journal line for a trade event, from the TradePlan (strategy.py)."""
    res = plan.result()
    opened, closed = plan.opened_at, plan.closed_at
    held = round((closed - opened).total_seconds() / 60, 1) if (opened and closed) else None
    stop_kind = None
    if plan.status == "STOPPED":
        stop_kind = "trailing" if len(plan.sl_moves) > 1 else "breakeven" if plan.sl_moves else "initial"
    return {
        "event": kind, "id": plan.id, "session": session, "origin": origin,
        "date": f"{ts:%Y-%m-%d}", "time": f"{ts:%H:%M:%S}", "logged_at": datetime.now().isoformat(timespec="seconds"),
        "opened": f"{opened:%H:%M:%S}" if opened else None, "closed": f"{closed:%H:%M:%S}" if closed else None,
        "option": plan.symbol, "strike": plan.strike, "side": plan.side, "direction": plan.direction,
        "delta": _r(plan.delta, 3), "iv": _r(plan.iv), "entry": _r(plan.entry), "sl": _r(plan.sl),
        "initial_sl": _r(plan.initial_sl), "sl_moves": list(plan.sl_moves), "target": _r(plan.target),
        "status": plan.status, "exit_price": _r(plan.exit_price),
        "exit_reason": plan.status if plan.exit_price is not None else None, "stop_kind": stop_kind,
        "lots": plan.lots, "qty": plan.qty, "capital_used": _r(plan.capital_used), "size_flag": plan.size_flag,
        "gross": res["gross"], "charges": res["charges"], "net": res["net"], "r_multiple": res["r_multiple"],
        "return_on_capital": res["return_on_capital"],
        "max_premium": _r(plan.max_premium), "min_premium": _r(plan.min_premium),
        "max_favourable": _r(plan.max_premium - plan.entry) if plan.max_premium is not None else None,
        "max_adverse": _r(plan.entry - plan.min_premium) if plan.min_premium is not None else None,
        "minutes_held": held, "reasons": list(plan.reasons), "confirmations": plan.confirmations,
        "fut_entry": _r(plan.underlying_entry), "fut_exit": _r(plan.fut_exit), "claude": dict(plan.claude or {}),
        "premium_path": [list(x) for x in plan.premium_path][-400:], "note": note,
    }


def other_record(kind, ts, origin, session, **extra):
    """SKIPPED / CLAUDE_VIEW lines."""
    rec = {"event": kind, "id": extra.get("id"), "session": session, "origin": origin, "date": f"{ts:%Y-%m-%d}",
           "time": f"{ts:%H:%M:%S}", "logged_at": datetime.now().isoformat(timespec="seconds"),
           "option": extra.get("symbol"), "strike": extra.get("strike"), "side": extra.get("side"),
           "note": extra.get("note", "")}
    if kind == "SKIPPED":
        rec.update(reason=extra.get("reason"), reasons=extra.get("reasons") or [],
                   confirmations=extra.get("confirmations"), claude=extra.get("claude") or {"verdict": "off"},
                   fut=_r(extra.get("fut")))
    else:
        v = dict(extra.get("view") or {})
        rec["view"] = {k: v.get(k) for k in ("action", "strike", "side", "entry", "sl", "target", "confidence",
                                             "reasoning", "trigger", "risks", "why_asked", "accepted", "verdict")}
    return rec


def _minute(trade_id):
    return str(trade_id or "")[:15]              # "2026-12-04_1012"


def _key(rec):
    ev = rec.get("event")
    if ev in ("ENTRY", "EXIT", "SKIPPED"):
        return (rec.get("session"), rec.get("id"), ev)
    if ev == "SL_MOVED":
        return (rec.get("session"), rec.get("id"), ev, rec.get("time"), rec.get("sl"))
    return (rec.get("session"), rec.get("id"), ev, rec.get("time"))


class StrategyJournal:
    """Appends Engine A's events to the journal of one session (LIVE or SIM-<seed>) for one day.
    Use `record` as LiveStrategy.on_trade."""

    def __init__(self, path, session, day, data_dir=None, note=print):
        self.path, self.session, self.day = path, session, day
        self.data_dir = data_dir or (os.path.dirname(path) if path else P.DATA_DIR)
        self.note = note
        self.disabled = path is None or P.before_start(day, self.data_dir)
        self._lock = threading.Lock()
        self.keys, self.live_minutes, self.phantom = set(), set(), set()
        self.live_last, self.live_exit = {}, set()        # id -> last LIVE event time; ids with a LIVE EXIT
        self.written = self.suppressed = 0
        if path is not None:
            _check_file(path, session)
        if not self.disabled:
            self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("session") == self.session and r.get("date") == str(self.day):
                    self._remember(r)

    def _remember(self, r):
        self.keys.add(_key(r))
        if r.get("origin") == "LIVE":
            i = r.get("id")
            self.live_minutes.add(_minute(i))               # any live record claims its minute
            self.live_last[i] = max(self.live_last.get(i, ""), str(r.get("time")))
            if r.get("event") == "EXIT":
                self.live_exit.add(i)

    def _allowed(self, r):
        ev, i, origin = r["event"], r.get("id"), r["origin"]
        if i in self.phantom or _key(r) in self.keys:
            return False
        if origin == "LIVE":
            return True
        if ev in ("ENTRY", "SKIPPED"):
            if _minute(i) in self.live_minutes:          # live wins: a different record exists for this minute
                if ev == "ENTRY":
                    self.phantom.add(i)
                return False
            return True
        if ev in ("SL_MOVED", "EXIT"):
            if i in self.live_exit:
                return False
            return str(r.get("time")) > self.live_last.get(i, "")
        return False                                     # CLAUDE_VIEW never comes from a replay

    def record(self, kind, plan, ts, origin, **extra):
        """LiveStrategy.on_trade. Returns True if a line was written."""
        if self.disabled or P.before_start(ts, self.data_dir):
            return False
        r = (trade_record(kind, plan, ts, origin, self.session, extra.get("note", "")) if kind in TRADE_EVENTS
             else other_record(kind, ts, origin, self.session, **extra))
        with self._lock:
            if not self._allowed(r):
                self.suppressed += 1
                return False
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(r, default=str) + "\n")
            except OSError as e:
                self.note(f"Engine A journal: could not write ({e})")
                return False
            self._remember(r)
            self.written += 1
        return True

    # ---- archive the day once the session is over (square-off passed)
    _archived = None

    def after_square_off(self, ts, square_off_at="15:20"):
        """Call with each published time: archives the day once (background thread) after the square-off."""
        if self.disabled or self._archived == str(self.day) or f"{ts:%H:%M}" < square_off_at:
            return
        self._archived = str(self.day)

        def run():
            import strategy_history as SH
            built = SH.ensure_archives(self.data_dir, source_of(self.path), force_days=[str(self.day)])
            if built:
                self.note(f"Engine A history: archived {', '.join(built)}")
        threading.Thread(target=run, daemon=True).start()


def _check_file(path, session):
    """LIVE and SIM never mix: a SIM session only in *_SIM.jsonl, LIVE only in the Upstox journal."""
    sim_file, sim_session = source_of(path) == "SIM", str(session).startswith("SIM")
    if sim_file != sim_session:
        raise ValueError(f"session {session} cannot be written to {os.path.basename(path)}")


def read(path, day=None, session=None):
    """All records of the journal (optionally of one day / session), file order."""
    out = []
    if not path or not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if (day is None or r.get("date") == str(day)) and (session is None or r.get("session") == session):
                out.append(r)
    return out
