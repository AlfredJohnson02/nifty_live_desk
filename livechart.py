"""Self-updating price chart: no page reruns, so no blinking and full screen stays on.

A tiny HTTP server (localhost, port 8502) runs inside the Streamlit process. It serves
  /plotly.js   the Plotly library (from the installed plotly package, no internet needed)
  /fig?...     the current price chart as JSON, built from the collector's latest state (fig_response; kind=session:
               the Overview's live chart, candle_chart.py). A server left running by older code of this process is
               replaced automatically (SERVER_VERSION).
  /footprint.json?tf=5&row=5&ratio=3   today's footprint data (footprint_chart.py) for the Volume Footprint tab
  /footprint   the Volume Footprint chart as a standalone page (own window / second monitor)
  /strategy.json?tf=1   Engine A's session (Trades & Claude tab, strategy_charts.payload): KPIs, open trade, trades,
               activity feed, candles and trade marks for the self-updating component (strategy_view.py)
The chart on the page is an HTML component whose JavaScript fetches /fig every few seconds and
redraws it in place with Plotly.react. Streamlit never re-creates it, so it never flashes, and
its own full-screen button (browser full screen) is not interrupted by refreshes.

ONE source of truth for "is the desk running, and what is its data" (desk()), valid across processes: the server
answers for the collector of its own process when that one runs; otherwise for the desk that holds data/desk.lock
(a live pid) using the state it publishes every poll to data/live_state.json. So with two copies of the app open,
whichever owns the port shows the running desk. The port is bound exclusively (Windows would otherwise let a second
process bind it too and answer requests from the wrong copy).
"""
import importlib
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import plotly.io as pio
from plotly.offline import get_plotlyjs

import charts

PORT = 8502


def _today_ist():
    try:
        import feeds
        return feeds.today_ist()
    except Exception:
        return None
_lock = threading.Lock()
SHARED_MAX_AGE = 120          # seconds: an older data/live_state.json does not count as "the desk is running"
_shared = {"key": None, "state": None}


def shared_state(data_dir=None):
    """The state published by a collector running in ANOTHER process (data/desk.lock pid alive), or None.
    Read from data/live_state.json, cached on the file's modification time."""
    import paths as P
    data_dir = data_dir or P.DATA_DIR
    pid = P.lock_holder(data_dir)
    if not pid or pid == os.getpid():
        return None
    path = os.path.join(data_dir, "live_state.json")
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return None
    if time.time() - mt > SHARED_MAX_AGE:
        return None
    if _shared["key"] != (path, mt):
        try:
            with open(path, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            return _shared["state"] if _shared["key"] and _shared["key"][0] == path else None
        _shared.update(key=(path, mt), state=st)
    st = _shared["state"]
    d = (st or {}).get("desk") or {}
    if d.get("pid") not in (None, pid):            # published by another (older) process: not the running desk
        return None
    return st


def desk(data_dir=None):
    """(state, running, status, origin) for the chart server: this process's collector when it runs, else the
    running desk of another process (shared file), else this process's last state with running=False."""
    reg = _registry()
    gs, rn, stf = reg.get("get_state"), reg.get("running"), reg.get("status")
    s = gs() if gs else None
    run = rn() if rn else bool(s)
    if run:
        return s, True, (stf() if stf else "live"), f"this app (pid {os.getpid()})"
    sh = shared_state(data_dir)
    if sh is not None:
        d = sh.get("desk") or {}
        return sh, True, d.get("status") or "live", f"desk in another app window (pid {d.get('pid') or '?'})"
    return s, False, (stf() if stf else "stopped"), f"this app (pid {os.getpid()})"


class _ExclusiveServer(ThreadingHTTPServer):
    """No SO_REUSEADDR: on Windows that lets two processes listen on 8502 at once. SO_EXCLUSIVEADDRUSE there."""
    allow_reuse_address = False

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _mod():
    """This module as currently loaded (Streamlit may reload it after an edit): handlers call through it."""
    return sys.modules.get("livechart") or sys.modules[__name__]


def _registry():
    """Lives on the sys module, so it survives Streamlit reloading this file after an edit: one server per
    process, always using the latest get_state and the latest charts module."""
    reg = getattr(sys, "_livechart_registry", None)
    if reg is None:
        reg = sys._livechart_registry = {"get_state": None, "server": None, "running": None, "status": None}
    return reg


def _live_or_saved():
    """(state, running, status, origin) of the running desk, or the last saved session when none runs."""
    s, run, status, origin = desk()
    if run and s:
        return s, run, status, origin
    try:
        fc = sys.modules.get("footprint_chart") or importlib.import_module("footprint_chart")
        saved = fc.saved_state()
    except Exception as e:
        print(f"[livechart] last session: {e}")
        saved = None
    if saved:
        return saved, True, "closed", "last saved session (desk stopped)"
    return s, run, status, origin


def footprint_response(q):
    """/footprint.json: the live footprint, or the last saved session ("Market closed") when no desk runs."""
    try:
        fc = sys.modules.get("footprint_chart") or importlib.import_module("footprint_chart")
        s, run, status, origin = _live_or_saved()
        return 200, fc.payload(s, q, running=run, today=_today_ist(), origin=origin, status=status)
    except Exception as e:          # the page keeps its last good chart
        return 200, json.dumps({"error": str(e)}).encode()


def footprint_adjusted(ch, s, h, tf, q):
    """The original footprint (charts.footprint_figure) with the Order flow tab's adjustments, cached per poll."""
    cc = sys.modules.get("candle_chart") or importlib.import_module("candle_chart")
    oc = sys.modules.get("orderflow_chart") or importlib.import_module("orderflow_chart")
    def build():
        win = cc.window_for(cc.live_candles(s), q.get("fw0", "09:15"), q.get("fw1", "15:30"), q.get("ffollow") == "1")
        return ch.footprint_figure(s, h, tf=tf, row=int(q.get("row", 5)), cell=q.get("cell", "sxb"),
                                   ratio=float(q.get("ratio", 3)), window=win, delta=q.get("delta") == "1",
                                   cvd=q.get("cvd") == "1")
    return oc._cached(s, ("fpc", h, tf) + tuple(sorted(q.items())), build)


def fig_response(q):
    """/fig: (HTTP code, JSON body) for the query q. Module level and called through _mod(), so a server started by
    older code still answers with the current charts (Streamlit reloads edited modules; the thread stays)."""
    s = (_live_or_saved() if q.get("kind") == "orderflow" or "fw0" in q else desk())[0]
    if not s:
        return 200, b"null"
    ch = sys.modules.get("charts") or charts           # the latest version after a code reload
    try:
        h, tf, n = int(q.get("h", 800)), int(q.get("tf", 1)), int(q.get("n", 150))
        if q.get("kind") == "orderflow":               # Order flow tab: price + profile + order flow
            oc = sys.modules.get("orderflow_chart") or importlib.import_module("orderflow_chart")
            fig = oc.from_query(s, q, h)
            if fig is None:
                return 200, b"null"
        elif q.get("kind") == "session":                 # Overview: the Session replay chart on live data
            cc = sys.modules.get("candle_chart") or importlib.import_module("candle_chart")
            fig = cc.live_figure(s, h, tf, q.get("w0", "09:15"), q.get("w1", "15:30"), q.get("follow", "1") == "1",
                                 who=q.get("who", "engine"))
            if fig is None:
                return 200, b"null"
        elif q.get("kind") == "triggers":
            fig = ch.triggers_figure(s, h)
        elif q.get("kind") == "footprint" and "fw0" in q:   # Order flow tab footprint + its controls
            fig = footprint_adjusted(ch, s, h, tf, q)
            if fig is None:
                return 200, b"null"
        elif q.get("kind") == "footprint":
            fig = ch.footprint_figure(s, h, tf=tf, n_bars=n)
            if fig is None:
                return 200, b"null"
        else:
            fig = ch.price_figure(s, h, with_flow=q.get("flow") == "1", tf=tf, n_candles=n)
        fig.update_layout(uirevision="keep")
        return 200, pio.to_json(fig, validate=False).encode("utf-8")
    except Exception as e:          # keep the last good chart on screen
        return 500, json.dumps({"error": str(e)}).encode()


SERVER_VERSION = 3            # bump when the handler itself changes: an older server in this process is restarted


def _retire_stale(reg):
    """A server started by older code of this process (no / another version): stop it so start() binds a new one."""
    srv = reg.get("server")
    if srv in (None, "external") or getattr(srv, "version", 1) == SERVER_VERSION:
        return
    try:
        srv.shutdown()
        srv.server_close()
    except Exception as e:
        print(f"[livechart] could not stop the old chart server: {e}")
    reg["server"] = None


def start(get_state, running=None, status=None):
    """Start the server once per process. get_state() returns the latest state dict (or None); running() says
    whether the collector runs (the footprint shows "Start the desk" when it doesn't); status() is the collector's
    status ("live", "simulating", "closed"...): Engine A's LIVE badge and toasts only while live."""
    with _lock:
        reg = _registry()
        reg["get_state"] = get_state
        reg["running"] = running
        reg["status"] = status
        _retire_stale(reg)
        if reg["server"] is not None:
            return
        js = get_plotlyjs().encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "max-age=86400" if ctype.endswith("javascript") else "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _footprint(self, u):
                code, body = _mod().footprint_response({k: v[0] for k, v in parse_qs(u.query).items()})
                self._send(code, body, "application/json")

            def _strategy(self, u):
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                try:
                    sc = sys.modules.get("strategy_charts") or importlib.import_module("strategy_charts")
                    s, run, status, _ = _mod().desk()
                    live = status in ("live", "simulating")
                    self._send(200, sc.payload(s, q, running=run, today=_today_ist(), live=live), "application/json")
                except Exception as e:          # the page keeps its last good data
                    self._send(200, json.dumps({"error": str(e)}).encode(), "application/json")

            def do_GET(self):
                u = urlparse(self.path)
                if u.path == "/strategy.json":
                    return self._strategy(u)
                if u.path == "/plotly.js":
                    return self._send(200, js, "application/javascript")
                if u.path in ("/footprint", "/footprint/"):
                    fv = sys.modules.get("footprint_view") or importlib.import_module("footprint_view")
                    return self._send(200, fv.html(standalone=True).encode("utf-8"), "text/html; charset=utf-8")
                if u.path == "/footprint.json":
                    return self._footprint(u)
                if u.path != "/fig":
                    return self._send(404, b"", "text/plain")
                code, body = _mod().fig_response({k: v[0] for k, v in parse_qs(u.query).items()})
                self._send(code, body, "application/json")

        try:
            srv = _ExclusiveServer(("127.0.0.1", PORT), Handler)
        except OSError:                      # port busy (another copy of the app running): use that one. It serves
            # the running desk too, through desk() and the shared data/live_state.json.
            reg["server"] = "external"
            return
        srv.daemon_threads = True
        srv.version = SERVER_VERSION
        threading.Thread(target=srv.serve_forever, daemon=True, name="livechart").start()
        reg["server"] = srv


_HTML = """
<div id="wrap" style="position:relative;background:#000;width:100%;height:__H__px">
  <button id="fs" title="Full screen (Esc to leave)" style="position:absolute;right:8px;top:4px;z-index:10;
    background:#161616;color:#e5e7eb;border:1px solid #333;border-radius:8px;padding:4px 10px;cursor:pointer;
    font:13px Segoe UI,Arial">&#x26F6; Full screen</button>
  <div id="chart" style="width:100%;height:100%"></div>
  <div id="msg" style="position:absolute;left:12px;top:8px;color:#9ca3af;font:13px Segoe UI,Arial">Loading chart...</div>
</div>
<script src="http://127.0.0.1:__PORT__/plotly.js"></script>
<script>
const H = __H__, EVERY = __EVERY__ * 1000, Q = "__Q__";
const wrap = document.getElementById("wrap"), chart = document.getElementById("chart"),
      msg = document.getElementById("msg"), fsBtn = document.getElementById("fs");
const cfg = {displaylogo: false, responsive: true, modeBarButtonsToRemove: ["lasso2d", "select2d"]};
let busy = false;
function curH() { return document.fullscreenElement ? window.innerHeight : H; }
async function tick() {
  if (busy) return; busy = true;
  try {
    const r = await fetch("http://127.0.0.1:__PORT__/fig?" + Q + "&h=" + curH(), {cache: "no-store"});
    const f = await r.json();
    if (f && f.data) {
      f.layout.height = curH(); f.layout.autosize = true; f.layout.uirevision = "keep";
      await Plotly.react(chart, f.data, f.layout, cfg);
      msg.style.display = "none";
    } else if (!f) { msg.textContent = "Waiting for data (the footprint appears after the first candle closes)..."; msg.style.display = "block"; }
  } catch (e) { msg.textContent = "Chart server not reachable (restart the app)"; msg.style.display = "block"; }
  busy = false;
}
fsBtn.onclick = () => document.fullscreenElement ? document.exitFullscreen() : wrap.requestFullscreen();
document.addEventListener("fullscreenchange", () => {
  wrap.style.height = document.fullscreenElement ? "100vh" : H + "px";
  fsBtn.innerHTML = document.fullscreenElement ? "&#x2715; Exit full screen" : "&#x26F6; Full screen";
  tick();
});
tick(); setInterval(tick, EVERY);
</script>
"""


def render(height, every, flow, tf, n_candles, kind="price", extra=""):
    """Put the self-updating chart on the page. Same arguments -> same element, so Streamlit keeps it as is.
    extra: more query parameters ("a=1&b=2"), e.g. the Overview chart's time window."""
    import streamlit.components.v1 as components
    reg = _registry()
    srv = reg.get("server")
    if reg.get("get_state") is not None and srv not in (None, "external") and getattr(srv, "version", 1) != SERVER_VERSION:
        start(reg["get_state"], reg.get("running"), reg.get("status"))      # replace a server left by older code
    q = f"kind={kind}&flow={1 if flow else 0}&tf={tf}&n={n_candles}" + (f"&{extra}" if extra else "")
    html = (_HTML.replace("__H__", str(int(height))).replace("__EVERY__", str(max(1, int(every))))
            .replace("__Q__", q).replace("__PORT__", str(PORT)))
    components.html(html, height=int(height) + 6)
