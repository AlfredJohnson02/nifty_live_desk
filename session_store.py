"""Today's session on disk, so a start or restart can resume the whole trading day from 09:15.

Folder per day (Upstox live):   data/session/<YYYY-MM-DD>/
           (Simulator):         data/session_SIM/<YYYY-MM-DD>/seed_<n>/
  futures_1m.csv     every closed 1-min futures bar: time, o, h, l, c, volume, pv (sum price x volume, for an
                     exact VWAP), oi, source (live / backfill / sim)
  spot_1m.csv        every closed 1-min NIFTY 50 spot bar: time, o, h, l, c, source
  chain_1m.jsonl     one compact option-chain snapshot per minute (ATM +/-10 strikes, CE and PE:
                     ltp, bid, ask, oi, prev_oi, iv, delta, theta, volume)
  options_backfill/  cached Upstox option candles (resume.py)
Order flow: the footprint CSV (data/footprint_<date>.csv live; <session folder>/footprint.csv in the Simulator)
written by orderflow.py, with an "estimated" column for minutes rebuilt from candles.
The trigger journal (data/trade_triggers.jsonl) restores signals and open paper trades.

Writes are append-only, one small write per file per closed minute, done by a background thread: the poll loop
only puts a line in a queue. A failure to write is counted and noted, never raised.
"""
from __future__ import annotations

import csv
import json
import os
import queue
import threading
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

import analytics as A
from orderflow import FlowBar, load_footprint_csv

OPEN_T, CLOSE_T = time(9, 15), time(15, 30)
FUT_HEADER = ["time", "o", "h", "l", "c", "volume", "pv", "oi", "source"]
SPOT_HEADER = ["time", "o", "h", "l", "c", "source"]
LEG_FIELDS = ("ltp", "bid", "ask", "oi", "oi_prev", "iv", "delta", "theta", "volume")


@dataclass
class Minute:
    """One closed 1-minute slice of the session, from any source. t = minute START (India time, naive)."""
    t: datetime
    o: float
    h: float
    l: float
    c: float
    v: float = 0.0
    pv: float = 0.0
    oi: Optional[float] = None
    spot: Optional[Tuple[float, float, float, float]] = None     # o, h, l, c
    chain: Optional[A.Chain] = None
    flow: Optional[FlowBar] = None
    source: str = "saved"              # saved (this desk wrote it) / backfill (Upstox candles) / sim
    flow_saved: bool = False           # flow came from the footprint CSV (don't log it again)

    @property
    def hhmm(self):
        return f"{self.t:%H:%M}"


# ------------------------------------------------------------------------------------------------- minute maths
def session_minutes(day: date, until: datetime) -> List[datetime]:
    """Minute starts from 09:15 up to (not including) `until`, capped at 15:29."""
    t = datetime.combine(day, OPEN_T)
    end = min(until, datetime.combine(day, CLOSE_T))
    out = []
    while t + timedelta(minutes=1) <= end:
        out.append(t)
        t += timedelta(minutes=1)
    return out


def find_gaps(have: Iterable[datetime], day: date, until: datetime) -> List[Tuple[datetime, datetime]]:
    """Minutes between 09:15 and `until` with no data, as inclusive (first, last) minute-start ranges."""
    have = set(have)
    return runs([t for t in session_minutes(day, until) if t not in have])


def runs(ts: Iterable[datetime]) -> List[Tuple[datetime, datetime]]:
    out: List[List[datetime]] = []
    for t in sorted(set(ts)):
        if out and t - out[-1][1] == timedelta(minutes=1):
            out[-1][1] = t
        else:
            out.append([t, t])
    return [(a, b) for a, b in out]


def expand(rs: List[Tuple[datetime, datetime]]) -> List[datetime]:
    out = []
    for a, b in rs:
        t = a
        while t <= b:
            out.append(t)
            t += timedelta(minutes=1)
    return out


def fmt_runs(rs: List[Tuple[datetime, datetime]]) -> str:
    return ", ".join(f"{a:%H:%M}" + (f"-{b:%H:%M}" if b != a else "") for a, b in rs) or "none"


def merge_minutes(saved: Dict[datetime, Minute], backfill: Dict[datetime, Minute]) -> List[Minute]:
    """One time-ordered list, no duplicates. Saved minutes win; a backfilled minute only fills what is missing
    (or a missing spot candle / chain / flow of a saved minute)."""
    out: Dict[datetime, Minute] = {}
    for t in set(saved) | set(backfill):
        s, b = saved.get(t), backfill.get(t)
        if s is None:
            out[t] = b
            continue
        if b is not None:
            s.spot = s.spot or b.spot
            s.chain = s.chain or b.chain
            if s.flow is None and b.flow is not None:
                s.flow = b.flow
        out[t] = s
    return [out[t] for t in sorted(out)]


# ------------------------------------------------------------------------------------------------- chain <-> json
def chain_to_json(t: datetime, chain: A.Chain, fut: Optional[float], step: int = 50, each_side: int = 10) -> dict:
    atm = chain.atm(step)
    s = {}
    for k, legs in chain.strikes.items():
        if abs(k - atm) > each_side * step:
            continue
        s[str(k)] = {side: [getattr(l, f) for f in LEG_FIELDS] for side, l in legs.items() if l is not None}
    return {"t": f"{t:%H:%M}", "spot": chain.spot, "fut": fut, "est": bool(getattr(chain, "estimated", False)), "s": s}


def chain_from_json(d: dict) -> A.Chain:
    ch = A.Chain(spot=d.get("spot") or 0.0, estimated=bool(d.get("est")))
    for k, legs in (d.get("s") or {}).items():
        k = int(k)
        ch.strikes[k] = {side: A.Leg(**dict(zip(LEG_FIELDS, vals)), symbol=f"NIFTY {k} {side}")
                         for side, vals in legs.items()}
    return ch


# ------------------------------------------------------------------------------------------------- the store
class SessionStore:
    def __init__(self, root: str, day: date, footprint_path: Optional[str] = None, sub: Optional[str] = None,
                 note=print):
        self.day = day
        self.dir = os.path.join(root, day.isoformat(), *( [sub] if sub else []))
        self.fut_path = os.path.join(self.dir, "futures_1m.csv")
        self.spot_path = os.path.join(self.dir, "spot_1m.csv")
        self.chain_path = os.path.join(self.dir, "chain_1m.jsonl")
        self.opt_dir = os.path.join(self.dir, "options_backfill")
        self.footprint_path = footprint_path or os.path.join(self.dir, "footprint.csv")
        self.note = note
        self.errors = 0
        self._q: "queue.Queue" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    # ---- writing (background thread) ----
    def _start(self):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._writer, daemon=True, name="session-store")
                self._thread.start()

    def _writer(self):
        while True:
            path, header, line = self._q.get()
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                new = not os.path.exists(path)
                with open(path, "a", newline="", encoding="utf-8") as f:
                    if header and new:
                        csv.writer(f).writerow(header)
                    if isinstance(line, str):
                        f.write(line + "\n")
                    else:
                        csv.writer(f).writerow(line)
            except Exception as e:                       # a write failure must never stop the desk
                self.errors += 1
                if self.errors in (1, 10, 100):
                    try:
                        self.note(f"Session store: write failed ({e}); the desk keeps running")
                    except Exception:
                        pass
            finally:
                self._q.task_done()

    def _put(self, path, header, line):
        self._start()
        self._q.put((path, header, line))

    def write_fut(self, t: datetime, o, h, l, c, v, pv, oi=None, source="live"):
        self._put(self.fut_path, FUT_HEADER, [f"{t:%H:%M}", repr(float(o)), repr(float(h)), repr(float(l)),
                                              repr(float(c)), repr(float(v or 0)), repr(float(pv or 0)),
                                              "" if oi is None else oi, source])

    def write_spot(self, t: datetime, o, h, l, c, source="live"):
        self._put(self.spot_path, SPOT_HEADER, [f"{t:%H:%M}", repr(float(o)), repr(float(h)), repr(float(l)),
                                                repr(float(c)), source])

    def write_chain(self, t: datetime, chain: A.Chain, fut: Optional[float]):
        try:
            line = json.dumps(chain_to_json(t, chain, fut), separators=(",", ":"))
        except Exception:
            return
        self._put(self.chain_path, None, line)

    def write_minute(self, m: Minute):
        """A replayed (backfilled / simulated) minute, so a later restart restores it instead of fetching again."""
        self.write_fut(m.t, m.o, m.h, m.l, m.c, m.v, m.pv, m.oi, m.source)
        if m.spot:
            self.write_spot(m.t, *m.spot, source=m.source)
        if m.chain is not None:
            self.write_chain(m.t, m.chain, m.c)

    def flush(self, timeout: float = 5.0):
        """Wait (up to timeout) until queued lines are on disk."""
        import time as _t
        end = _t.time() + timeout
        while self._q.unfinished_tasks and _t.time() < end:
            _t.sleep(0.01)

    # ---- reading (restore) ----
    def _t(self, hhmm: str) -> datetime:
        return datetime.combine(self.day, datetime.strptime(hhmm[:5], "%H:%M").time())

    def _csv(self, path) -> List[List[str]]:
        try:
            with open(path, newline="", encoding="utf-8") as f:
                rows = list(csv.reader(f))
            return rows[1:]
        except OSError:
            return []

    def load_minutes(self, until: datetime) -> Dict[datetime, Minute]:
        """Everything saved for minutes before `until` (first copy of a minute wins)."""
        out: Dict[datetime, Minute] = {}
        f = lambda x: float(x) if x not in ("", None) else None
        for r in self._csv(self.fut_path):
            try:
                t = self._t(r[0])
                if t in out or t + timedelta(minutes=1) > until:
                    continue
                out[t] = Minute(t, float(r[1]), float(r[2]), float(r[3]), float(r[4]), f(r[5]) or 0.0,
                                f(r[6]) or 0.0, f(r[7]) if len(r) > 7 else None, source="saved")
            except (ValueError, IndexError):
                continue
        for r in self._csv(self.spot_path):
            try:
                t = self._t(r[0])
                if t in out and out[t].spot is None:
                    out[t].spot = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except (ValueError, IndexError):
                continue
        try:
            with open(self.chain_path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        d = json.loads(line)
                        t = self._t(d["t"])
                        if t in out and out[t].chain is None:
                            out[t].chain = chain_from_json(d)
                    except (ValueError, KeyError, TypeError):
                        continue
        except OSError:
            pass
        return out

    def load_footprint(self) -> Dict[datetime, FlowBar]:
        out = {}
        for hhmm, fb in load_footprint_csv(self.footprint_path).items():
            try:
                out[self._t(hhmm)] = fb
            except ValueError:
                continue
        return out

    def size_mb(self) -> float:
        tot = 0
        for base, _, files in os.walk(self.dir):
            for n in files:
                try:
                    tot += os.path.getsize(os.path.join(base, n))
                except OSError:
                    pass
        return tot / 1e6


def latest_saved_day(root: str, before_or_on: date) -> Optional[date]:
    """Most recent day folder with saved futures minutes (for offline restore)."""
    best = None
    try:
        for n in os.listdir(root):
            try:
                d = date.fromisoformat(n[:10])
            except ValueError:
                continue
            if d <= before_or_on and os.path.exists(os.path.join(root, n, "futures_1m.csv")):
                best = d if best is None or d > best else best
    except OSError:
        pass
    return best


def read_journal(path: Optional[str], day: date, session_key: str) -> List[dict]:
    """Journal records of one day and one session ("LIVE" or "SIM-<seed>"). Old records without a session field
    count as LIVE."""
    out = []
    if not path or not os.path.exists(path):
        return out
    pre = day.isoformat()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if pre not in line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if str(r.get("created", ""))[:10] != pre:
                    continue
                if r.get("session", "LIVE") != session_key:
                    continue
                out.append(r)
    except OSError:
        pass
    return out
