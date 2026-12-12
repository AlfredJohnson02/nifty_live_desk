"""Upstox Market Data Feed V3 (WebSocket) for the Live Desk: streaming futures, options and spot.

One connection per desk (a normal account allows 2), subscribed to
  * Nifty current-month futures      full   LTP, last traded qty, volume today, 5-level depth, total buy/sell qty, OI
  * NIFTY 50 index                   ltpc   spot
  * current-expiry options, ATM +/-10 strikes, CE + PE (42 keys)   full   bid/ask, depth, volume, OI, Greeks, IV
    (the V3 "full" message for an option already carries optionGreeks and iv, so no separate option_greeks mode;
    the startup log lists the fields each mode really returned).
The option window re-centres (subscribe new strikes, unsubscribe old ones, same connection) when spot moves more
than 2 strikes from the subscribed ATM.

Protocol (official V3 only): GET /v3/feed/market-data-feed/authorize -> a one-time wss:// URL; connect; send JSON
subscription requests as BINARY frames; every message back is a protobuf FeedResponse (MarketDataFeedV3.proto,
compiled module shipped in the official upstox-python-sdk). The SDK's own streamer is not used: it connects without
the authorize step and turns TLS certificate checks off; here we control reconnects and re-authorize every time.

Threads: UpstoxStream runs the socket in a background thread and keeps the latest quote per instrument plus a
queue of futures ticks for orderflow.OrderFlow.on_tick(). The collector keeps its ~2 s loop and builds the same
event dict as the REST poll from this in-memory state (WsEvents.event). Every decoded futures / option update is
recorded to data/ticks/<YYYY-MM-DD>/<instrument>.parquet (buffered, written every 45 s and at shutdown).
All times are India time (IST, naive datetimes), whatever the PC's time zone.
"""
from __future__ import annotations

import dataclasses
import json
import os
import queue
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

import analytics as A
import feeds

AUTHORIZE_URL = "https://api.upstox.com/v3/feed/market-data-feed/authorize"
BACKOFF_S = (1, 2, 5, 10, 30)           # reconnect delays; stays at 30 s after that
STALE_S = 10.0                          # no futures update for this long (market hours) = stale -> REST fallback
SILENT_RECONNECT_S = 15.0               # connected but no futures update this long (market hours): reconnect
FLUSH_EVERY_S = 45.0                    # tick files written every 45 s (and at shutdown)
REST_CHAIN_EVERY_S = 300.0              # previous-day OI / previous close / PCR from REST every 5 minutes
EACH_SIDE = 10                          # ATM +/-10 strikes, CE + PE = 42 option keys
RECENTRE_STRIKES = 2                    # re-centre when spot is MORE than 2 strikes away from the subscribed ATM
MAX_FULL_KEYS = 2000                    # normal account: full mode up to 2000 instruments


class AuthError(RuntimeError):
    """The access token is expired / invalid (HTTP 401): retrying cannot help, the user must log in again."""


def _pb():
    from upstox_client.feeder.proto import MarketDataFeedV3_pb2   # official compiled MarketDataFeedV3.proto
    return MarketDataFeedV3_pb2


def ist(ms) -> Optional[datetime]:
    """Epoch milliseconds -> India time (naive)."""
    if not ms:
        return None
    return datetime.fromtimestamp(int(ms) / 1000, feeds.IST).replace(tzinfo=None)


# ================================================================================================ decoding
def decode(buf: bytes):
    """Raw WebSocket message -> FeedResponse protobuf."""
    return _pb().FeedResponse.FromString(buf)


def _nz(x):
    return x if x else None                    # proto3: an absent number reads as 0


def parse_feed(feed, feed_ts: Optional[datetime] = None, recv_ts: Optional[datetime] = None) -> dict:
    """One instrument's Feed -> a flat quote dict (missing fields = None). Keys:
    mode, ltp, ltt (last trade time, IST), ltq, cp, vtt (volume traded today), atp, oi, iv, tbq, tsq,
    bid, ask, bid_qty, ask_qty, depth {"buy": [{price, quantity, orders}], "sell": [...]}, delta, theta, gamma,
    vega, rho, feed_ts, recv_ts."""
    q = {"mode": None, "ltp": None, "ltt": None, "ltq": None, "cp": None, "vtt": None, "atp": None, "oi": None,
         "iv": None, "tbq": None, "tsq": None, "bid": None, "ask": None, "bid_qty": None, "ask_qty": None,
         "depth": None, "delta": None, "theta": None, "gamma": None, "vega": None, "rho": None,
         "feed_ts": feed_ts, "recv_ts": recv_ts}
    which = feed.WhichOneof("FeedUnion")
    ltpc = quote1 = greeks = levels = None
    if which == "ltpc":
        q["mode"], ltpc = "ltpc", feed.ltpc
    elif which == "fullFeed":
        ff = feed.fullFeed
        sub = ff.WhichOneof("FullFeedUnion")
        if sub == "marketFF":
            m = ff.marketFF
            q["mode"] = "full"
            ltpc = m.ltpc if m.HasField("ltpc") else None
            levels = list(m.marketLevel.bidAskQuote) if m.HasField("marketLevel") else []
            greeks = m.optionGreeks if m.HasField("optionGreeks") else None
            q.update(atp=_nz(m.atp), vtt=_nz(m.vtt), oi=_nz(m.oi), iv=_nz(m.iv), tbq=_nz(m.tbq), tsq=_nz(m.tsq))
        elif sub == "indexFF":
            q["mode"] = "full_index"
            ltpc = ff.indexFF.ltpc if ff.indexFF.HasField("ltpc") else None
    elif which == "firstLevelWithGreeks":
        f = feed.firstLevelWithGreeks
        q["mode"] = "option_greeks"
        ltpc = f.ltpc if f.HasField("ltpc") else None
        quote1 = f.firstDepth if f.HasField("firstDepth") else None
        greeks = f.optionGreeks if f.HasField("optionGreeks") else None
        q.update(vtt=_nz(f.vtt), oi=_nz(f.oi), iv=_nz(f.iv))
    if ltpc is not None:
        q.update(ltp=_nz(ltpc.ltp), ltt=ist(ltpc.ltt), ltq=_nz(ltpc.ltq), cp=_nz(ltpc.cp))
    if levels:
        q["depth"] = {"buy": [{"price": x.bidP, "quantity": x.bidQ, "orders": None} for x in levels],
                      "sell": [{"price": x.askP, "quantity": x.askQ, "orders": None} for x in levels]}
        quote1 = levels[0]
    if quote1 is not None:
        q.update(bid=_nz(quote1.bidP), ask=_nz(quote1.askP), bid_qty=_nz(quote1.bidQ), ask_qty=_nz(quote1.askQ))
    if greeks is not None:
        q.update(delta=greeks.delta, theta=greeks.theta, gamma=greeks.gamma, vega=greeks.vega, rho=greeks.rho)
    return q


def field_names(feed) -> str:
    """'fullFeed.marketFF: ltpc{ltp,ltt,ltq,cp} marketLevel.bidAskQuote[5]{...} optionGreeks{...} vtt oi ...'
    (what one update really carried; logged once per mode at startup)."""
    from google.protobuf import json_format
    d = json_format.MessageToDict(feed, preserving_proto_field_name=True)

    def walk(x):
        if isinstance(x, dict):
            return " ".join(k + (("{" + walk(v) + "}") if isinstance(v, dict) else
                                 (f"[{len(v)}]" + ("{" + walk(v[0]) + "}" if v and isinstance(v[0], dict) else ""))
                                 if isinstance(v, list) else "") for k, v in x.items())
        return ""
    for path in (("fullFeed", "marketFF"), ("fullFeed", "indexFF"), ("firstLevelWithGreeks",), ("ltpc",)):
        cur, ok = d, True
        for p in path:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                ok = False
                break
        if ok:
            return ".".join(path) + ": " + walk(cur)
    return walk(d)


def request(method: str, keys: List[str], mode: Optional[str] = None) -> bytes:
    """A V3 subscription request, sent as a BINARY frame."""
    r = {"guid": uuid.uuid4().hex, "method": method, "data": {"instrumentKeys": list(keys)}}
    if mode:
        r["data"]["mode"] = mode
    return json.dumps(r).encode("utf-8")


# ================================================================================================ tick files
TICK_COLUMNS = ("exch_time", "feed_time", "recv_time", "instrument_key", "ltp", "ltq", "vtt", "bid", "ask",
                "bid_qty", "ask_qty", "tbq", "tsq", "oi", "iv", "delta", "theta", "gamma", "vega")


def _schema():
    import pyarrow as pa
    ts = pa.timestamp("ms")
    types = {"exch_time": ts, "feed_time": ts, "recv_time": ts, "instrument_key": pa.string()}
    return pa.schema([(c, types.get(c, pa.float64())) for c in TICK_COLUMNS])


def safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(s)).strip("_") or "unknown"


class TickRecorder:
    """Buffers every decoded futures / option update and writes data/ticks/<YYYY-MM-DD>/<instrument>.parquet.
    Parquet files cannot be appended to, so a flush rewrites the file with the new rows added (temp file, then
    rename: a crash never leaves half a file). A restart the same day carries on in the same files."""

    def __init__(self, root: str, note=print):
        self.root, self.note = root, note
        self._buf: Dict[Tuple[str, str], List[dict]] = {}
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()      # one flush at a time (background and final)
        self._flusher: Optional[threading.Thread] = None
        self.rows_written = 0
        self.errors = 0
        self.last_flush = time.monotonic()

    def add(self, name: str, key: str, q: dict):
        recv = q.get("recv_ts") or feeds.now_ist()
        row = {c: q.get(c) for c in TICK_COLUMNS[4:]}
        row.update(exch_time=q.get("ltt"), feed_time=q.get("feed_ts"), recv_time=recv, instrument_key=key)
        with self._lock:
            self._buf.setdefault((recv.strftime("%Y-%m-%d"), safe_name(name)), []).append(row)

    def pending(self) -> int:
        with self._lock:
            return sum(len(v) for v in self._buf.values())

    def flush_in_background(self):
        """Write the buffer in its own thread, so the socket thread never waits on the disk."""
        self.last_flush = time.monotonic()
        if self._flusher is None or not self._flusher.is_alive():
            self._flusher = threading.Thread(target=self.flush, daemon=True, name="tick-recorder")
            self._flusher.start()

    def flush(self):
        with self._flush_lock:
            return self._flush()

    def _flush(self):
        with self._lock:
            buf, self._buf = self._buf, {}
        self.last_flush = time.monotonic()
        if not buf:
            return 0
        import pyarrow as pa
        import pyarrow.parquet as pq
        n = 0
        for (day, name), rows in buf.items():
            path = os.path.join(self.root, day, f"{name}.parquet")
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                new = pa.Table.from_pylist(rows, schema=_schema())
                if os.path.exists(path):
                    new = pa.concat_tables([pq.read_table(path).cast(_schema()), new])
                tmp = path + ".tmp"
                pq.write_table(new, tmp, compression="zstd")
                os.replace(tmp, path)
                n += len(rows)
            except Exception as e:                   # recording must never stop the desk
                self.errors += 1
                if self.errors in (1, 10, 100):
                    self.note(f"Tick recorder: could not write {path} ({e})")
        self.rows_written += n
        return n


def read_ticks(path: str):
    """A recorded tick file as a pandas DataFrame (for replay / backtests)."""
    import pyarrow.parquet as pq
    return pq.read_table(path).to_pandas()


# ================================================================================================ the stream
class _WsConn:
    """websockets' sync client behind the small interface UpstoxStream uses (tests pass a fake with the same)."""

    def __init__(self, url):
        from websockets.sync.client import connect
        from websockets.exceptions import InvalidStatus
        try:
            self.ws = connect(url, open_timeout=15, close_timeout=3, max_size=2 ** 24, ping_interval=20,
                              ping_timeout=20)
        except InvalidStatus as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code in (401, 403):
                raise AuthError(f"WebSocket refused the login (HTTP {code})") from None
            raise

    def send(self, data: bytes):
        self.ws.send(data)                          # bytes -> a binary frame, as V3 requires

    def recv(self, timeout: float):
        return self.ws.recv(timeout=timeout)        # raises TimeoutError when nothing arrived

    def close(self):
        self.ws.close()


class UpstoxStream:
    """The WebSocket in a background thread + the latest quote per instrument.

    option_keys: {(strike, "CE"/"PE"): instrument_key} for EVERY strike of the expiry (UpstoxFeed.option_keys()),
    so the window can re-centre. authorize() -> wss URL and connect(url) -> connection are injectable for tests."""

    def __init__(self, token: str, fut_key: str, index_key: str, option_keys: Dict[Tuple[int, str], str],
                 strike_step: int = 50, each_side: int = EACH_SIDE, tick_dir: Optional[str] = None, note=print,
                 authorize: Optional[Callable[[], str]] = None, connect: Optional[Callable[[str], object]] = None,
                 market_open: Optional[Callable[[], bool]] = None, clock: Callable[[], float] = time.monotonic,
                 fixtures_dir: Optional[str] = None, fut_label: str = "NIFTY_FUT", sleep=None):
        self.token, self.fut_key, self.index_key = token, fut_key, index_key
        self.option_keys = dict(option_keys)
        self.key_info = {v: k for k, v in self.option_keys.items()}          # key -> (strike, side)
        self.step, self.n = strike_step, each_side
        self.note = note
        self._authorize = authorize or self._authorize_http
        self._connect = connect or _WsConn
        self.market_open = market_open or (lambda: True)
        self.clock = clock
        self.fixtures_dir = fixtures_dir
        self.fut_label = fut_label
        self.recorder = TickRecorder(tick_dir, note) if tick_dir else None
        self.quotes: Dict[str, dict] = {}
        self.lock = threading.Lock()
        self._ticks: deque = deque(maxlen=200_000)
        self.center: Optional[int] = None
        self.opt_subscribed: set = set()          # option keys we want subscribed now
        self._pending: "queue.Queue" = queue.Queue()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ws = None
        self._sleep = sleep or self._stop.wait
        self.state = "idle"                        # connecting / connected / reconnecting / auth_failed / stopped
        self.auth_failed = False
        self.error: Optional[str] = None
        self.started_at: Optional[float] = None
        self.connected_at: Optional[float] = None
        self.last_fut_update: Optional[float] = None
        self.last_update: Optional[float] = None
        self._rate: deque = deque()
        self.updates = 0
        self.reconnects = 0
        self.market_status: Dict[str, str] = {}
        self._logged_modes: set = set()
        self._fixtures_saved = 0

    # ---------------------------------------------------------------- window
    def window(self, atm: int) -> set:
        keys = set()
        for i in range(-self.n, self.n + 1):
            for side in ("CE", "PE"):
                k = self.option_keys.get((atm + i * self.step, side))
                if k:
                    keys.add(k)
        return keys

    def recenter(self, spot: Optional[float]) -> Tuple[set, set]:
        """Move the option window when spot is more than 2 strikes from the subscribed ATM.
        Returns (keys subscribed, keys unsubscribed); the socket thread sends them (no reconnect)."""
        if not spot:
            return set(), set()
        atm = int(round(spot / self.step) * self.step)
        if self.center is not None and abs(atm - self.center) <= RECENTRE_STRIKES * self.step:
            return set(), set()
        new = self.window(atm)
        sub, unsub = new - self.opt_subscribed, self.opt_subscribed - new
        if self.center is not None and (sub or unsub):
            self.note(f"WebSocket: option window re-centred {self.center} -> {atm} "
                      f"(+{len(sub)} / -{len(unsub)} keys)")
        self.center, self.opt_subscribed = atm, new
        with self.lock:                            # no frozen quotes for strikes we no longer stream
            for k in unsub:
                self.quotes.pop(k, None)
        if unsub:
            self._pending.put(("unsub", sorted(unsub), None))
        if sub:
            self._pending.put(("sub", sorted(sub), "full"))
        return sub, unsub

    def subscriptions(self) -> List[Tuple[str, List[str]]]:
        """Everything that should be subscribed now, as (mode, keys)."""
        full = [self.fut_key] + sorted(self.opt_subscribed)
        assert len(full) <= MAX_FULL_KEYS
        return [("full", full), ("ltpc", [self.index_key])]

    def label(self, key: str) -> str:
        if key == self.fut_key:
            return self.fut_label
        if key in self.key_info:
            k, side = self.key_info[key]
            return f"NIFTY_{k}_{side}"
        return safe_name(key)

    # ---------------------------------------------------------------- control
    def start(self, spot: Optional[float] = None):
        if spot:
            self.recenter(spot)
        while not self._pending.empty():          # the first connect subscribes the whole window anyway
            self._pending.get_nowait()
        self.started_at = self.clock()
        self._thread = threading.Thread(target=self._run, daemon=True, name="upstox-ws")
        self._thread.start()
        return self

    def stop(self, timeout: float = 5.0):
        """Unsubscribe, close the socket, write the buffered ticks."""
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)
        self._close(unsubscribe=True)             # if the thread could not (e.g. stuck connecting)
        if self.recorder is not None:
            self.recorder.flush()
        self.state = "stopped"

    def stopped(self) -> bool:
        return self._stop.is_set()

    # ---------------------------------------------------------------- reading (collector thread)
    def snapshot(self) -> Dict[str, dict]:
        with self.lock:
            return {k: dict(v) for k, v in self.quotes.items()}

    def drain_ticks(self) -> List[dict]:
        out = []
        while True:
            try:
                out.append(self._ticks.popleft())
            except IndexError:
                return out

    def fut_age(self) -> Optional[float]:
        return None if self.last_fut_update is None else self.clock() - self.last_fut_update

    def healthy(self) -> bool:
        """Futures updates are arriving (one in the last 10 s)."""
        a = self.fut_age()
        return a is not None and a <= STALE_S and not self.auth_failed and not self.stopped()

    def stale(self) -> bool:
        """Should be streaming but is not: started more than 10 s ago and no futures update for 10 s."""
        if self.healthy() or self.started_at is None:
            return False
        return (self.clock() - self.started_at) > STALE_S

    def rate(self) -> float:
        now = self.clock()
        while self._rate and now - self._rate[0] > 10:
            self._rate.popleft()
        return len(self._rate) / 10.0

    def status(self) -> dict:
        return {"state": self.state, "healthy": self.healthy(), "stale": self.stale(),
                "updates_per_sec": round(self.rate(), 1), "fut_age": self.fut_age(),
                "last_age": None if self.last_update is None else self.clock() - self.last_update,
                "reconnects": self.reconnects, "auth_failed": self.auth_failed, "error": self.error,
                "options": len(self.opt_subscribed), "center": self.center, "updates": self.updates,
                "ticks_written": self.recorder.rows_written if self.recorder else 0,
                "market_status": dict(self.market_status)}

    # ---------------------------------------------------------------- socket thread
    def _authorize_http(self) -> str:
        try:
            body = feeds.http_json(AUTHORIZE_URL, headers={"Authorization": f"Bearer {self.token}"}, timeout=10)
        except RuntimeError as e:
            if "HTTP 401" in str(e):
                raise AuthError(str(e)) from None
            raise
        d = body.get("data") or {}
        url = d.get("authorized_redirect_uri") or d.get("authorizedRedirectUri")
        if body.get("status") != "success" or not url:
            raise RuntimeError(f"authorize gave no wss:// URL: {str(body)[:200]}")
        return url

    def _send(self, ws, method, keys, mode=None):
        for i in range(0, len(keys), 500):         # keep each request small
            ws.send(request(method, keys[i:i + 500], mode))

    def _close(self, unsubscribe=False):
        ws, self._ws = self._ws, None
        if ws is None:
            return
        try:
            if unsubscribe:
                keys = [k for _, ks in self.subscriptions() for k in ks]
                self._send(ws, "unsub", keys)
        except Exception:
            pass
        try:
            ws.close()
        except Exception:
            pass

    def _run(self):
        attempt = 0
        while not self._stop.is_set():
            try:
                self.state = "connecting" if self.reconnects == 0 and attempt == 0 else "reconnecting"
                url = self._authorize()           # a fresh one-time wss:// URL every (re)connect
                self._ws = self._connect(url)
                for mode, keys in self.subscriptions():
                    if keys:
                        self._send(self._ws, "sub", keys, mode)
                while not self._pending.empty():  # already covered by the full subscription above
                    self._pending.get_nowait()
                self.state, self.connected_at, self.error = "connected", self.clock(), None
                self.note(f"WebSocket connected: futures + {len(self.opt_subscribed)} options (full), "
                          f"NIFTY 50 (ltpc), ATM {self.center}")
                got = False
                while not self._stop.is_set():
                    self._send_pending()
                    try:
                        msg = self._ws.recv(1.0)
                    except TimeoutError:
                        msg = None
                    if msg is not None:
                        if self._on_message(msg) and not got:
                            got, attempt = True, 0
                    if self.recorder is not None and time.monotonic() - self.recorder.last_flush > FLUSH_EVERY_S:
                        self.recorder.flush_in_background()
                    if self._silent():
                        raise RuntimeError(f"no futures update for {SILENT_RECONNECT_S:.0f} s")
            except AuthError as e:
                self.auth_failed, self.state, self.error = True, "auth_failed", str(e)
                self.note(f"WebSocket: Upstox refused the token ({e}). Log in to Upstox again.")
                break
            except Exception as e:
                if self._stop.is_set():
                    break
                self.error = str(e) or type(e).__name__
                self._close()
                delay = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
                attempt += 1
                self.reconnects += 1
                self.state = "reconnecting"
                self.note(f"WebSocket dropped ({self.error}); reconnecting in {delay} s")
                self._sleep(delay)
        self._close(unsubscribe=True)
        if self.recorder is not None:
            self.recorder.flush()
        if not self.auth_failed:
            self.state = "stopped"

    def _send_pending(self):
        while True:
            try:
                method, keys, mode = self._pending.get_nowait()
            except queue.Empty:
                return
            self._send(self._ws, method, keys, mode)

    def _silent(self) -> bool:
        if self.connected_at is None or not self.market_open():
            return False
        since = max(self.connected_at, self.last_fut_update or 0)
        return self.clock() - since > SILENT_RECONNECT_S

    def _on_message(self, buf) -> bool:
        """Decode one message, update the quotes. True if it carried instrument data."""
        if isinstance(buf, str):                  # V3 sends binary; a text frame is an error / notice
            self.note(f"WebSocket text message: {buf[:200]}")
            return False
        recv = feeds.now_ist()
        try:
            resp = decode(buf)
        except Exception as e:
            self.note(f"WebSocket: could not decode a message ({e})")
            return False
        pb = _pb()
        if resp.HasField("marketInfo"):
            for seg, st in resp.marketInfo.segmentStatus.items():
                name = pb.MarketStatus.Name(st) if isinstance(st, int) else str(st)
                if self.market_status.get(seg) != name:
                    self.market_status[seg] = name
                    if seg in ("NSE_FO", "NSE_INDEX"):
                        self.note(f"WebSocket market status {seg}: {name}")
        if not resp.feeds:
            return False
        feed_ts = ist(resp.currentTs)
        now = self.clock()
        self._maybe_save_fixture(buf, resp)
        for key, f in resp.feeds.items():
            q = parse_feed(f, feed_ts, recv)
            self._log_fields(key, f, q)
            with self.lock:
                self.quotes[key] = q
                if key == self.fut_key and q["ltp"]:
                    self._ticks.append({"ts": q["ltt"] or feed_ts or recv, "ltp": q["ltp"], "vtt": q["vtt"],
                                        "bid": q["bid"], "ask": q["ask"], "tbq": q["tbq"], "tsq": q["tsq"],
                                        "depth": q["depth"], "ltq": q["ltq"]})
                    self.last_fut_update = now
            self.last_update = now
            self.updates += 1
            self._rate.append(now)
            if self.recorder is not None and key != self.index_key:
                self.recorder.add(self.label(key), key, q)
        return True

    def _log_fields(self, key, f, q):
        kind = "futures" if key == self.fut_key else "index" if key == self.index_key else "option"
        tag = (kind, q["mode"])
        if tag in self._logged_modes:
            return
        self._logged_modes.add(tag)
        try:
            names = field_names(f)
        except Exception as e:
            names = f"(could not list: {e})"
        extra = ""
        if kind != "index":
            have = [n for n, ok in (("OI", q["oi"] is not None), ("5-level depth", bool(q["depth"])),
                                    ("Greeks", q["delta"] is not None), ("IV", q["iv"] is not None),
                                    ("total buy/sell qty", q["tbq"] is not None)) if ok]
            missing = [n for n in ("OI", "5-level depth", "Greeks", "IV", "total buy/sell qty") if n not in have]
            extra = f" | present: {', '.join(have) or 'none'}" + (f"; absent: {', '.join(missing)}" if missing else "")
        self.note(f"WebSocket {kind} update ({q['mode']} mode, {self.label(key)}): {names}{extra}")

    def _maybe_save_fixture(self, buf, resp):
        """The first live run saves a few real messages as test fixtures (tests/fixtures/upstox_v3/live_*.bin)."""
        if not self.fixtures_dir or self._fixtures_saved >= 6:
            return
        try:
            if self._fixtures_saved == 0 and os.path.isdir(self.fixtures_dir) and any(
                    n.startswith("live_") for n in os.listdir(self.fixtures_dir)):
                self._fixtures_saved = 99          # already have real samples
                return
            os.makedirs(self.fixtures_dir, exist_ok=True)
            kinds = "".join("F" if k == self.fut_key else "I" if k == self.index_key else "O" for k in resp.feeds)
            path = os.path.join(self.fixtures_dir, f"live_{self._fixtures_saved:02d}_{kinds[:20]}.bin")
            with open(path, "wb") as fh:
                fh.write(buf)
            meta = os.path.join(self.fixtures_dir, "live_meta.json")
            with open(meta, "w", encoding="utf-8") as fh:
                json.dump({"fut_key": self.fut_key, "index_key": self.index_key,
                           "option_keys": {k: list(v) for k, v in self.key_info.items()},
                           "saved": feeds.now_ist().isoformat(timespec="seconds")}, fh, indent=1)
            self._fixtures_saved += 1
        except OSError:
            self._fixtures_saved = 99


# ================================================================================================ events
def _iv(iv):
    return iv / 100 if iv and iv > 3 else iv      # same rule as the REST chain (percent -> fraction)


class WsEvents:
    """Builds the collector's event dict (same keys as UpstoxFeed.fetch) from the stream's in-memory state.
    Option fields the stream lacks (previous-day OI, previous close, PCR, strikes outside the +/-10 window) come
    from one REST /option/chain call at startup and every 5 minutes."""

    def __init__(self, stream: UpstoxStream, feed, note=print, clock=time.monotonic):
        self.stream, self.feed, self.note, self.clock = stream, feed, note, clock
        self.rows = None
        self.rows_at: Optional[float] = None
        self._err = None

    def refresh_rest(self, force=False):
        if not force and self.rows_at is not None and self.clock() - self.rows_at < REST_CHAIN_EVERY_S:
            return False
        self.rows_at = self.clock()               # also on failure: retry in 5 minutes, never every 2 s
        try:
            self.rows = self.feed.chain_rows() or self.rows
            self._err = None
            return True
        except Exception as e:
            if str(e) != self._err:
                self._err = str(e)
                self.note(f"REST option chain (prev-day OI) failed: {e}; using the last one")
            return False

    def _overlay(self, quotes):
        keys = self.stream.option_keys

        def ov(k, side, leg):
            q = quotes.get(keys.get((k, side)))
            if not q or not q.get("ltp"):
                return leg
            g = {}
            if q.get("delta") is not None:
                g = {"delta": q["delta"], "theta": q["theta"], "gamma": q["gamma"], "vega": q["vega"]}
            return dataclasses.replace(
                leg, ltp=q["ltp"], oi=q["oi"] if q["oi"] is not None else leg.oi,
                volume=q["vtt"] if q["vtt"] is not None else leg.volume,
                bid=q["bid"] or leg.bid, ask=q["ask"] or leg.ask,
                buy_qty=q["bid_qty"] if q["bid_qty"] is not None else leg.buy_qty,
                sell_qty=q["ask_qty"] if q["ask_qty"] is not None else leg.sell_qty,
                depth=q["depth"] or leg.depth, iv=_iv(q["iv"]) if q["iv"] else leg.iv,
                prev_close=leg.prev_close or q.get("cp"), **g)
        return ov

    def _ws_only_chain(self, quotes, spot):
        ch = A.Chain(spot=spot)
        for (k, side), key in self.stream.option_keys.items():
            q = quotes.get(key)
            if not q or not q.get("ltp"):
                continue
            ch.strikes.setdefault(k, {})[side] = A.Leg(
                ltp=q["ltp"], oi=q["oi"], volume=q["vtt"], bid=q["bid"], ask=q["ask"], buy_qty=q["bid_qty"],
                sell_qty=q["ask_qty"], depth=q["depth"], iv=_iv(q["iv"]), delta=q["delta"], gamma=q["gamma"],
                theta=q["theta"], vega=q["vega"], symbol=f"NIFTY {k} {side}", prev_close=q.get("cp"))
        return ch

    def event(self, now: Optional[datetime] = None) -> Optional[dict]:
        quotes = self.stream.snapshot()
        fq, iq = quotes.get(self.stream.fut_key), quotes.get(self.stream.index_key)
        spot = iq.get("ltp") if iq else None
        if not spot and self.rows:
            spot = self.rows[0].get("underlying_spot_price")
        if not spot or not fq or not fq.get("ltp"):
            return None
        now = now or feeds.now_ist()
        if self.rows:
            chain, wide = self.feed.chains_from_rows(self.rows, spot, overlay=self._overlay(quotes))
        else:
            chain = self._ws_only_chain(quotes, spot)
            wide = chain
        vol = fq.get("vtt")
        dv = 0.0
        if vol is not None:
            dv = 0.0 if self.feed.prev_vol is None else max(0.0, vol - self.feed.prev_vol)
            self.feed.prev_vol = vol
        return {"ts": now, "spot": spot, "fut": fq["ltp"], "fut_vol": dv,
                "fut_bid": fq.get("bid"), "fut_ask": fq.get("ask"),
                "fut_vwap_exchange": fq.get("atp"), "fut_close": fq.get("cp"),
                "fut_buy_qty": fq.get("tbq"), "fut_sell_qty": fq.get("tsq"),
                "fut_oi": fq.get("oi"), "fut_depth": fq.get("depth"),
                "pcr_upstox": self.rows[0].get("pcr") if self.rows else None, "chain": chain, "chain_wide": wide,
                "feed": "ws", "fut_ltt": fq.get("ltt")}


def feed_ticks_to_flow(flow, ticks: List[dict]) -> int:
    """Every futures update -> OrderFlow.on_tick (and the real order book -> on_depth). Returns ticks fed."""
    if flow is None:
        return 0
    flow.set_tick_mode(True)
    for t in ticks:
        flow.on_tick(t["ts"], t["ltp"], t.get("vtt"), t.get("bid"), t.get("ask"))
    if ticks:
        last = ticks[-1]
        flow.on_depth(last.get("tbq"), last.get("tsq"), last.get("depth"))
    return len(ticks)
