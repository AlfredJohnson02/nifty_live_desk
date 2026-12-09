"""ONE shared, process-safe store between the page and the desk: data/desk_commands.sqlite (SQLite, WAL).

  commands   id, kind ("exit"), trade_id, price (shown on the card), reason, batch, status, result (JSON), created,
             handled, handler
             status: pending -> claimed -> done (exited) / skipped (already closed) / failed (no live price, error)
  heartbeat  one row per running desk: pid, beat (unix time), info (JSON: status, session, engine block check, ...)

Page:  submit(...) -> wait(ids, timeout) -> results; desks() for "Desk: connected · last heartbeat 2s ago".
Desk:  collector's command loop (every 0.5 s, on every start path): beat(); pending(); claim(); finish().
A desk only claims commands for trades it knows (two desks never fight over one trade); a command is claimed once
(UPDATE ... WHERE status = 'pending'), so a trade is never closed twice. Every action is timestamped in the table.
"""
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from typing import Dict, Iterable, List, Optional

import paths as P

DB = "desk_commands.sqlite"
FINAL = ("done", "skipped", "failed")


def path(data_dir=None) -> str:
    return os.path.join(os.path.abspath(data_dir or P.DATA_DIR), DB)


def _iso():
    import feeds
    return feeds.now_ist().replace(tzinfo=None).isoformat(timespec="seconds")


def _conn(data_dir=None) -> sqlite3.Connection:
    c = sqlite3.connect(path(data_dir), timeout=5, isolation_level=None)       # autocommit; explicit BEGIN below
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=5000")
    c.execute("""CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, kind TEXT NOT NULL, trade_id TEXT,
                 price REAL, reason TEXT, batch TEXT, status TEXT NOT NULL DEFAULT 'pending', result TEXT,
                 created TEXT, handled TEXT, handler TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS commands_status ON commands(status)")
    c.execute("CREATE TABLE IF NOT EXISTS heartbeat (pid INTEGER PRIMARY KEY, beat REAL, info TEXT)")
    return c


def _row(r) -> dict:
    d = dict(r)
    d["result"] = json.loads(d["result"]) if d.get("result") else None
    return d


# ------------------------------------------------------------------------------------------------ page
def submit(kind: str, trade_id: str, price: Optional[float] = None, reason: Optional[str] = None,
           batch: Optional[str] = None, data_dir=None) -> str:
    """Queue a command. An exit already pending / claimed for the same trade is reused (no double exit)."""
    with closing(_conn(data_dir)) as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            old = c.execute("SELECT id FROM commands WHERE kind=? AND trade_id=? AND status IN ('pending','claimed')",
                            (kind, trade_id)).fetchone()
            if old:
                c.execute("COMMIT")
                return old["id"]
            cid = uuid.uuid4().hex[:12]
            c.execute("INSERT INTO commands (id, kind, trade_id, price, reason, batch, created) VALUES (?,?,?,?,?,?,?)",
                      (cid, kind, trade_id, price, reason, batch, _iso()))
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    print(f"[desk commands] {_iso()} {kind} {trade_id} queued ({reason}) id {cid}")
    return cid


def get(ids: Iterable[str], data_dir=None) -> Dict[str, dict]:
    ids = list(ids)
    if not ids:
        return {}
    with closing(_conn(data_dir)) as c:
        rows = c.execute(f"SELECT * FROM commands WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
    return {r["id"]: _row(r) for r in rows}


def wait(ids: Iterable[str], timeout: float = 8.0, data_dir=None, every: float = 0.25) -> Dict[str, dict]:
    """Poll until every command is final or `timeout` s passed. Returns the rows (some may still be pending)."""
    ids = list(ids)
    end = time.time() + timeout
    while True:
        rows = get(ids, data_dir)
        if all(rows.get(i, {}).get("status") in FINAL for i in ids) or time.time() >= end:
            return rows
        time.sleep(every)


def record(kind: str, trade_id: str, status: str, result: dict, price=None, reason=None, batch=None,
           data_dir=None, handler="page (desk stopped)") -> str:
    """A command handled on the page itself (fallback when no desk runs): stored final, like the desk's."""
    cid = uuid.uuid4().hex[:12]
    now = _iso()
    with closing(_conn(data_dir)) as c:
        c.execute("INSERT INTO commands (id, kind, trade_id, price, reason, batch, status, result, created, handled, "
                  "handler) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, kind, trade_id, price, reason, batch, status, json.dumps(result), now, now, handler))
    print(f"[desk commands] {now} {kind} {trade_id} {status} by {handler}")
    return cid


def desks(data_dir=None, max_age: float = 5.0) -> List[dict]:
    """Desks with a heartbeat in the last max_age seconds: [{"pid", "age", "info"}], freshest first."""
    with closing(_conn(data_dir)) as c:
        rows = c.execute("SELECT * FROM heartbeat").fetchall()
    now = time.time()
    out = [{"pid": r["pid"], "age": now - r["beat"], "info": json.loads(r["info"] or "{}")} for r in rows]
    return sorted([d for d in out if d["age"] <= max_age], key=lambda d: d["age"])


# ------------------------------------------------------------------------------------------------ desk
def beat(info: dict, data_dir=None, pid: Optional[int] = None):
    with closing(_conn(data_dir)) as c:
        c.execute("INSERT OR REPLACE INTO heartbeat (pid, beat, info) VALUES (?,?,?)",
                  (pid or os.getpid(), time.time(), json.dumps(info, default=str)))


def beat_end(data_dir=None, pid: Optional[int] = None):
    with closing(_conn(data_dir)) as c:
        c.execute("DELETE FROM heartbeat WHERE pid=?", (pid or os.getpid(),))


def pending(kind: str = "exit", data_dir=None) -> List[dict]:
    with closing(_conn(data_dir)) as c:
        rows = c.execute("SELECT * FROM commands WHERE kind=? AND status='pending' ORDER BY created", (kind,)).fetchall()
    return [_row(r) for r in rows]


def claim(cid: str, handler: str, data_dir=None) -> bool:
    """Take a pending command (atomic: only one desk / one call ever gets it)."""
    with closing(_conn(data_dir)) as c:
        n = c.execute("UPDATE commands SET status='claimed', handler=? WHERE id=? AND status='pending'",
                      (handler, cid)).rowcount
    return n == 1


def finish(cid: str, status: str, result: dict, data_dir=None):
    with closing(_conn(data_dir)) as c:
        c.execute("UPDATE commands SET status=?, result=?, handled=? WHERE id=?",
                  (status, json.dumps(result, default=str), _iso(), cid))
    print(f"[desk commands] {_iso()} {cid} {status}: {result.get('msg') or result.get('status')}")
