"""Self-updating price chart: no page reruns, so no blinking and full screen stays on.

A tiny HTTP server (localhost, port 8502) runs inside the Streamlit process. It serves
  /plotly.js   the Plotly library (from the installed plotly package, no internet needed)
  /fig?...     the current price chart as JSON, built from the collector's latest state
  /footprint.json?tf=5&row=5&ratio=3   today's footprint data (footprint_chart.py) for the Volume Footprint tab
  /footprint   the Volume Footprint chart as a standalone page (own window / second monitor)
The chart on the page is an HTML component whose JavaScript fetches /fig every few seconds and
redraws it in place with Plotly.react. Streamlit never re-creates it, so it never flashes, and
its own full-screen button (browser full screen) is not interrupted by refreshes.
"""
import importlib
import json
import sys
import threading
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


def _registry():
    """Lives on the sys module, so it survives Streamlit reloading this file after an edit: one server per
    process, always using the latest get_state and the latest charts module."""
    reg = getattr(sys, "_livechart_registry", None)
    if reg is None:
        reg = sys._livechart_registry = {"get_state": None, "server": None, "running": None}
    return reg


def start(get_state, running=None):
    """Start the server once per process. get_state() returns the latest state dict (or None); running() says
    whether the collector runs (the footprint shows "Start the desk" when it doesn't)."""
    with _lock:
        reg = _registry()
        reg["get_state"] = get_state
        reg["running"] = running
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
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                reg_ = _registry()
                gs, rn = reg_["get_state"], reg_.get("running")
                try:
                    fc = sys.modules.get("footprint_chart") or importlib.import_module("footprint_chart")
                    s = gs() if gs else None
                    run = rn() if rn else bool(s)
                    body = fc.payload(s, q, running=run, today=_today_ist())
                    self._send(200, body, "application/json")
                except Exception as e:          # the page keeps its last good chart
                    self._send(200, json.dumps({"error": str(e)}).encode(), "application/json")

            def do_GET(self):
                u = urlparse(self.path)
                if u.path == "/plotly.js":
                    return self._send(200, js, "application/javascript")
                if u.path in ("/footprint", "/footprint/"):
                    fv = sys.modules.get("footprint_view") or importlib.import_module("footprint_view")
                    return self._send(200, fv.html(standalone=True).encode("utf-8"), "text/html; charset=utf-8")
                if u.path == "/footprint.json":
                    return self._footprint(u)
                if u.path != "/fig":
                    return self._send(404, b"", "text/plain")
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                gs = _registry()["get_state"]
                s = gs() if gs else None
                if not s:
                    return self._send(200, b"null", "application/json")
                ch = sys.modules.get("charts") or charts           # the latest version after a code reload
                try:
                    h, tf, n = int(q.get("h", 800)), int(q.get("tf", 1)), int(q.get("n", 150))
                    if q.get("kind") == "triggers":
                        fig = ch.triggers_figure(s, h)
                    elif q.get("kind") == "footprint":
                        fig = ch.footprint_figure(s, h, tf=tf, n_bars=n)
                        if fig is None:
                            return self._send(200, b"null", "application/json")
                    else:
                        fig = ch.price_figure(s, h, with_flow=q.get("flow") == "1", tf=tf, n_candles=n)
                    fig.update_layout(uirevision="keep")
                    body = pio.to_json(fig, validate=False).encode("utf-8")
                    self._send(200, body, "application/json")
                except Exception as e:          # keep the last good chart on screen
                    self._send(500, json.dumps({"error": str(e)}).encode(), "application/json")

        try:
            srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        except OSError:                      # port busy (another copy of the app running): use that one
            reg["server"] = "external"
            return
        srv.daemon_threads = True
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


def render(height, every, flow, tf, n_candles, kind="price"):
    """Put the self-updating chart on the page. Same arguments -> same element, so Streamlit keeps it as is."""
    import streamlit.components.v1 as components
    q = f"kind={kind}&flow={1 if flow else 0}&tf={tf}&n={n_candles}"
    html = (_HTML.replace("__H__", str(int(height))).replace("__EVERY__", str(max(1, int(every))))
            .replace("__Q__", q).replace("__PORT__", str(PORT)))
    components.html(html, height=int(height) + 6)
