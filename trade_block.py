"""Kill switch 2: "Block further trades today". One small file, data/trade_block.json, shared by the page and the desk:

    {"day": "2026-12-07", "intervals": [["13:42:05", null]], "log": [{"at": "...", "action": "BLOCK", "by": "page"}]}

* intervals: when new entries are blocked, by the ENGINE's own clock ("HH:MM:SS"; null = still blocked). Checking the
  engine's time (not the wall clock) means a restart's catch-up replay blocks exactly the minutes the live run did.
* day: the session date. A file of another day blocks nothing (auto-reset at the next session).
* The engines call gate(data_dir) -> is_blocked(ts) right before a new entry would open (strategy.LiveStrategy._open,
  triggers.TriggerEngine._evaluate). Blocked signals are recorded as SKIPPED "Blocked – not taken". Open trades are
  not touched: their stop / target logic carries on.
"""
import json
import os
import threading
from datetime import datetime
from typing import Callable, Optional

import paths as P

FILE = "trade_block.json"
REASON = "Blocked – not taken"
_lock = threading.Lock()
_cache: dict = {}


def _now_ist() -> datetime:
    import feeds
    return feeds.now_ist().replace(tzinfo=None)


def _path(data_dir=None):
    return os.path.join(data_dir or P.DATA_DIR, FILE)


def load(data_dir=None) -> dict:
    """The file's content ({} if none / unreadable). Cached on the file's modification time."""
    p = _path(data_dir)
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return {}
    c = _cache.get(p)
    if c and c[0] == mt:
        return c[1]
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return c[1] if c else {}
    _cache[p] = (mt, d)
    return d


def _save(d, data_dir=None):
    p = _path(data_dir)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, p)


def status(day: str, data_dir=None) -> dict:
    """{"blocked": bool now, "since": "HH:MM:SS" of the current block, "intervals": [...], "log": [...]} for the
    session date `day` (another day's file: nothing blocked)."""
    day = str(day)[:10]                                # a date, a datetime or "YYYY-MM-DD..."
    d = load(data_dir)
    if d.get("day") != day:
        return {"blocked": False, "since": None, "intervals": [], "log": []}
    iv = d.get("intervals") or []
    cur = iv[-1] if iv and iv[-1][1] is None else None
    return {"blocked": cur is not None, "since": cur[0] if cur else None, "intervals": iv, "log": d.get("log") or []}


def set_blocked(on: bool, day: str, at: Optional[str] = None, data_dir=None, by: str = "page") -> dict:
    """Turn the block on / off for session `day` at engine time `at` ("HH:MM:SS", default now IST). Logged."""
    now = _now_ist()
    day = str(day)[:10]
    at = at or now.strftime("%H:%M:%S")
    with _lock:
        d = load(data_dir)
        if d.get("day") != day:                        # a new session: start clean
            d = {"day": day, "intervals": [], "log": []}
        else:
            d = json.loads(json.dumps(d))
        iv = d["intervals"]
        open_ = bool(iv and iv[-1][1] is None)
        if on and not open_:
            iv.append([at, None])
        elif not on and open_:
            iv[-1][1] = at
        else:
            return status(day, data_dir)               # nothing to change (double click)
        d["log"].append({"at": now.isoformat(timespec="seconds"), "action": "BLOCK" if on else "UNBLOCK",
                         "engine_time": at, "by": by})
        _save(d, data_dir)
        print(f"[trade block] {now:%Y-%m-%d %H:%M:%S} {'BLOCK' if on else 'UNBLOCK'} new trades for {day} "
              f"from {at}")
    return status(day, data_dir)


def is_blocked(ts: datetime, data_dir=None) -> bool:
    """True if a new entry at engine time ts falls inside a block interval of ts's session date."""
    d = load(data_dir)
    if not d or d.get("day") != ts.strftime("%Y-%m-%d"):
        return False
    t = ts.strftime("%H:%M:%S")
    return any(a <= t and (b is None or t < b) for a, b in d.get("intervals") or [])


def gate(data_dir=None) -> Callable[[datetime], bool]:
    """The engines' entry_gate for the live desk."""
    return lambda ts: is_blocked(ts, data_dir)
