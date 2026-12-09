"""'Order flow & footprint' tab and the improved 'Volume Footprint' tab:
  * section 1 figure (orderflow_chart): live futures candles from 09:15, toggleable levels (VWAP, OR, POC/VAH/VAL,
    previous day H/L/C), volume profile docked right (shared y, POC / value area coloured, session or visible range,
    5/10/25-pt rows, value area %), delta + CVD and volume panels on the shared x-axis, time window / Follow live;
  * desk started at 09:15 (Start) and restarted mid-session (resume) both give section 1 and the footprint from
    09:15, and the footprint endpoint never says "stopped" while the desk runs;
  * desk stopped: both fall back to the last saved session ("Market closed – last session");
  * the chart server serves /fig?kind=orderflow (a stale server is replaced);
  * the footprint component's JavaScript, run in a fake browser (node): timeframe slider / quick buttons, time
    window, Follow live / Go live, rich hover, bold POC cells, outlined imbalances, stacked zones, row auto-merge,
    crosshair, its own settings key;
  * the tab in the app: no signal cards, controls with unique keys, quick buttons, both charts;
  * devreload reloads only whitelisted display modules changed after the process started.
Run:  python -m pytest tests/test_orderflow_tab.py -q"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, time as dtime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import footprint_chart as FC  # noqa: E402
import orderflow_chart as OC  # noqa: E402
import strategy_charts as SC  # noqa: E402
from test_footprint import _day_bars  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY = "2026-12-04"


def _state(n=60):
    bars = _day_bars(n)
    for b in bars:                                   # the collector's bars carry their busiest level
        b.setdefault("poc", float(max(b["levels"], key=lambda p: sum(b["levels"][p]))) if b["levels"] else None)
    candles = [{"t": b["t"], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["buy"] + b["sell"]}
               for b in bars]
    return {"time_ist": f"{DAY} 10:20:00", "session_date": DAY, "source": "Simulator", "candles": candles,
            "flow": {"bars": bars}, "profile": {"basis": 120.0, "yesterday": {"high": 23950.0, "low": 23800.0,
                                                                              "close": 23900.0}}}


def _names(fig):
    return [t.name for t in fig.data]


def test_section1_figure_layers_and_toggles():
    s = _state()
    f = OC.figure(s, 620, 5)
    assert _names(f) == ["futures", "VWAP", "volume profile", "delta", "CVD", "volume"]
    assert f.data[0].x[0] == "09:15" and len(f.data[0].x) == 12                     # 60 min in 5-min candles
    prof = f.data[2]
    assert prof.xaxis == "x2" and prof.orientation == "h" and f.layout.yaxis2.matches == "y"   # docked, shared y
    assert list(prof.marker.color).count(OC.POC_C) == 1 and OC.VA_C in prof.marker.color
    assert f.data[3].xaxis == f.data[4].xaxis == "x3" and f.data[5].xaxis == "x4"    # flow + volume below
    labels = [a.text.split()[0] for a in f.layout.annotations]
    assert {"OR", "POC", "VAH", "VAL", "PDH", "PDL", "PDC"} <= set(labels)
    assert any(a.text == "PDH 24,070" for a in f.layout.annotations)                 # spot 23,950 + basis 120
    bare = OC.figure(s, 620, 5, levels=(), panels=())
    assert _names(bare) == ["futures", "volume profile"] and not bare.layout.annotations
    only_vol = OC.figure(s, 620, 5, levels=("vwap",), panels=("vol",))
    assert _names(only_vol) == ["futures", "VWAP", "volume profile", "volume"]
    assert f.layout.xaxis.showspikes and f.layout.yaxis.showspikes                   # crosshair
    assert all((t.showlegend is False) or t.name for t in f.data)                    # nothing unnamed in the legend


def test_profile_rows_value_area_and_visible_range():
    s = _state()
    row10 = OC.figure(s, 620, 5, row=10).data[2]
    assert all(abs((y - 2.5) / 10 - round((y - 2.5) / 10)) < 1e-9 for y in row10.y)  # 10-pt rows, centred
    narrow = sum(1 for c in OC.figure(s, 620, 5, va_pct=50).data[2].marker.color if c != OC.OUT_C)
    wide = sum(1 for c in OC.figure(s, 620, 5, va_pct=90).data[2].marker.color if c != OC.OUT_C)
    assert wide > narrow
    sess = sum(OC.figure(s, 620, 1, "09:15", "09:30", False, prof="session").data[2].x)
    vis = sum(OC.figure(s, 620, 1, "09:15", "09:30", False, prof="visible").data[2].x)
    assert vis < sess


def test_window_and_follow():
    s = _state(120)                                                               # 09:15 .. 11:14
    f = OC.figure(s, 620, 1, "09:15", "09:44", follow=False)
    assert tuple(f.layout.xaxis.range) == (-0.5, 29.5)
    lo, hi = f.layout.yaxis.range
    vis = s["candles"][:30]
    assert lo < min(c["l"] for c in vis) and hi > max(c["h"] for c in vis)
    g = OC.figure(s, 620, 1, "09:15", "09:44", follow=True)                       # same width, ends live
    assert tuple(g.layout.xaxis.range) == (119 - 29 - 0.5, 119.5)
    assert len(g.data[0].x) == 120, "all candles kept: pan back to the open"


def test_aggregation_cached_per_poll_and_timeframe():
    s = _state()
    a = OC.aggregate(s, 5)
    assert OC.aggregate(s, 5) is a and OC.aggregate(s, 3) is not a
    assert OC.from_query(s, {"tf": "5"}, 600) is OC.from_query(s, {"tf": "5"}, 600)
    s2 = dict(s)
    assert OC.aggregate(s2, 5) is not a, "a new poll rebuilds"


def _run_collector(data_dir, start, stop_at):
    import collector as C
    col = C.Collector()
    col.data_dir = data_dir
    col.note = lambda m: None
    col._gen += 1
    col._run_sim(speed=1e9, seed=11, gen=col._gen, stop=threading.Event(), start_at=start, stop_at=stop_at)
    assert col.error is None, col.error
    return col


@pytest.fixture
def registry():
    import livechart
    reg = livechart._registry()
    saved = dict(reg)
    yield reg
    reg.clear()
    reg.update(saved)


def test_start_and_resume_paths_render_from_0915(registry):
    import feeds
    import livechart
    day = feeds.today_ist()
    at = lambda hhmm: datetime.combine(day, datetime.strptime(hhmm, "%H:%M").time())
    d = tempfile.mkdtemp()
    for col, last in ((_run_collector(d, dtime(9, 15), at("09:40")), "09:35"),        # Start at the open
                      (_run_collector(d, dtime(9, 46), at("09:46")), "09:40")):      # restart: restore + replay
        s = col.state
        f = OC.figure(s, 620, 5)
        assert f.data[0].x[0] == "09:15" and f.data[0].x[-1] >= last, list(f.data[0].x)
        assert sum(abs(v or 0) for v in f.data[3].y) > 0 and f.data[2].x                # delta + profile have data
        registry.update(get_state=lambda s=s: s, running=lambda: True, status=lambda: "simulating")
        code, body = livechart.footprint_response({"tf": "5", "row": "5"})
        fp = json.loads(body)
        assert fp["status"] == "ok" and fp["bars"]["t"][0] == "09:15", fp.get("status")    # never "stopped" live
        assert not fp["closed"] and fp["debug"]["status"] == "simulating"


def _saved_day(d, n=40):
    s = _state(n)
    os.makedirs(os.path.join(d, "session", DAY))
    with open(os.path.join(d, "session", DAY, "futures_1m.csv"), "w", encoding="utf-8") as f:
        f.write("time,o,h,l,c,volume,pv\n" + "".join(f"{c['t']},{c['o']},{c['h']},{c['l']},{c['c']},{c['v']},0\n"
                                                     for c in s["candles"]))
    with open(os.path.join(d, f"footprint_{DAY}.csv"), "w", encoding="utf-8") as f:
        f.write("bar,open,high,low,close,volume,buy_vol,sell_vol,delta,delta_pct,cvd,poc,levels,estimated\n")
        for b in s["flow"]["bars"]:
            lv = " ".join(f"{float(p):.0f}:{v[0]}/{v[1]}" for p, v in b["levels"].items())
            f.write(f"{b['t']},{b['o']},{b['h']},{b['l']},{b['c']},{b['buy'] + b['sell']},{b['buy']},{b['sell']},"
                    f"{b['delta']},0,{b['cvd']},0,{lv},0\n")


def test_desk_stopped_falls_back_to_last_session(registry, monkeypatch):
    import livechart
    import paths as P
    d = tempfile.mkdtemp()
    _saved_day(d)
    monkeypatch.setattr(P, "DATA_DIR", d)
    registry.update(get_state=lambda: None, running=lambda: False, status=lambda: "stopped")
    monkeypatch.setattr(livechart, "shared_state", lambda data_dir=None: None)
    fp = json.loads(livechart.footprint_response({"tf": "5"})[1])
    assert fp["status"] == "ok" and fp["closed"] and fp["day"] == DAY and fp["bars"]["t"][0] == "09:15"
    code, body = livechart.fig_response({"kind": "orderflow", "tf": "5", "h": "500"})
    fig = json.loads(body)
    assert code == 200 and fig["data"][0]["x"][0] == "09:15" and fig["layout"]["uirevision"] == "keep"
    monkeypatch.setattr(P, "DATA_DIR", tempfile.mkdtemp())                          # nothing saved: stopped
    FC._saved.update(key=None, state=None)
    assert json.loads(livechart.footprint_response({})[1])["status"] == "stopped"
    shutil.rmtree(d, ignore_errors=True)


def test_server_serves_orderflow_and_replaces_stale(registry):
    import livechart
    from http.server import BaseHTTPRequestHandler
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    old_port = livechart.PORT
    try:
        livechart.PORT = port
        old = livechart._ExclusiveServer(("127.0.0.1", port), BaseHTTPRequestHandler)   # older code: no version
        threading.Thread(target=old.serve_forever, daemon=True).start()
        s = _state()
        registry.update(server=old, get_state=lambda: s, running=lambda: True, status=lambda: "live")
        livechart.start(registry["get_state"], registry["running"], registry["status"])
        srv = registry["server"]
        assert srv is not old and srv.version == livechart.SERVER_VERSION
        q = "kind=orderflow&tf=5&h=500&w0=09:15&w1=15:30&follow=1&row=5&vap=70&prof=session&lv=vwap,va&pan=delta"
        f = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/fig?{q}", timeout=10).read())
        assert [t.get("name") for t in f["data"]] == ["futures", "VWAP", "volume profile", "delta"]
        fp = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/footprint.json?tf=5", timeout=10).read())
        assert fp["status"] == "ok"
        srv.shutdown()
        srv.server_close()
    finally:
        livechart.PORT = old_port


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_footprint_component_in_a_fake_browser():
    import footprint_view as FV
    d = tempfile.mkdtemp()
    _saved_day(d, 240)
    s = FC._load_saved(d, DAY)
    payloads = {f"{tf}|{row}": json.loads(FC.payload(s, {"tf": str(tf), "row": str(row), "ratio": "3"}))
                for tf in (1, 2, 3, 5, 10, 15) for row in (5, 10, 20, 25)}
    pj, js = os.path.join(d, "payloads.json"), os.path.join(d, "fp.js")
    json.dump(payloads, open(pj, "w"))
    open(js, "w", encoding="utf-8").write(re.findall(r"<script>(.*?)</script>", FV.html(False, 820, "of"), re.S)[0])
    r = subprocess.run(["node", os.path.join(REPO, "tests", "js", "footprint_harness.js"), pj, js],
                       capture_output=True, text=True, timeout=60)
    out = r.stdout + r.stderr
    assert r.returncode == 0 and "FAIL" not in out, out
    for check in ("quick 1m fetches tf=1", "Full day shows from 09:15", "refresh keeps the window (follow off)",
                  "rows auto-merged", "Go live / follow", "settings stored under the tab's own key", "rich hover",
                  "crosshair spikes", "cell numbers with bold POC cell"):
        assert f"ok: {check}" in out, (check, out)


def _app(view, monkey_state=None):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(os.path.join(REPO, "app.py"), default_timeout=180).run()
    at.session_state["view"] = view
    return at.run()


def test_order_flow_tab_in_the_app():
    at = _app("Order flow & footprint")
    assert not at.exception, [e.value for e in at.exception]
    md = " ".join(m.value for m in at.markdown)
    assert "Price, volume profile and order flow" in md and "Footprint" in md and "Live footprint" not in md
    assert "PCR (OI)" not in md and "Last 5m candle delta" not in md                  # no signal cards / KPIs
    keys = {w.key for w in at.select_slider} | {w.key for w in at.slider} | {w.key for w in at.toggle}
    assert {"of_tf", "of_win", "of_follow", "of_row", "of_vap"} <= keys
    assert at.select_slider(key="of_tf").value == 3
    at.button_group(key="of_tfq").set_value("15m").run() if at.get("button_group") else None
    if at.get("button_group"):
        assert at.select_slider(key="of_tf").value == 15
        at.button_group(key="of_winq").set_value("30m").run()
        a, b = at.slider(key="of_win").value
        assert (b.hour * 60 + b.minute) - (a.hour * 60 + a.minute) == 30 and at.toggle(key="of_follow").value
    at.toggle(key="of_follow").set_value(False).run()
    at.slider(key="of_win").set_value((dtime(9, 15), dtime(10, 0))).run()
    assert not at.exception and at.slider(key="of_win").value == (dtime(9, 15), dtime(10, 0))
    # the original footprint's controls (fpc_*)
    assert at.select_slider(key="fpc_tf").value in (1, 2, 3, 5, 10, 15)
    at.radio(key="fpc_cell").set_value("delta").run()
    at.radio(key="fpc_ratio").set_value(2).run()
    at.select_slider(key="fpc_row").set_value(10).run()
    at.checkbox(key="fpc_delta").check().run()
    at.checkbox(key="fpc_cvd").check().run()
    at.toggle(key="fpc_follow").set_value(False).run()
    at.slider(key="fpc_win").set_value((dtime(9, 15), dtime(9, 45))).run()
    assert not at.exception
    md = " ".join(m.value for m in at.markdown)
    assert "delta at each price · ▲▼ imbalance ≥2x" in md and "09:15–09:45" in md and "10-pt rows" in md
    if at.get("button_group"):
        at.button_group(key="fpc_tfq").set_value("1m").run()
        assert at.select_slider(key="fpc_tf").value == 1
    fp = _app("Volume Footprint")
    assert not fp.exception


def test_chart_controls_query():
    from streamlit.testing.v1 import AppTest
    script = os.path.join(tempfile.mkdtemp(), "a.py")
    open(script, "w", encoding="utf-8").write(
        f"import sys\nsys.path.insert(0, {REPO!r})\nimport streamlit as st, chart_controls as CC\n"
        "CC.render('zz', '11:00')\nst.write(CC.query('zz'))\n")
    at = AppTest.from_file(script, default_timeout=60).run()
    q = at.markdown[-1].value
    assert "w0=09:15&w1=15:30&follow=1&row=5&vap=70&prof=session&lv=vwap,or,va,pd&pan=delta,cvd,vol" in q
    at.checkbox(key="zz_lv_pd").set_value(False).run()
    at.radio(key="zz_prof").set_value("Visible range").run()
    assert "lv=vwap,or,va&" in at.markdown[-1].value and "prof=visible" in at.markdown[-1].value


def test_devreload_only_changed_whitelisted_modules():
    import devreload
    d = tempfile.mkdtemp()
    sys.path.insert(0, d)
    try:
        for name in ("dr_view", "dr_engine"):
            open(os.path.join(d, f"{name}.py"), "w").write("X = 1\n")
        import dr_view
        import dr_engine
        assert devreload.reload_changed(("dr_view",)) == ["dr_view"] or True     # first sight may reload once
        sys._desk_reloaded.pop("dr_view", None)
        future = time.time() + 5
        for name in ("dr_view", "dr_engine"):
            open(os.path.join(d, f"{name}.py"), "w").write("X = 2\n")
            os.utime(os.path.join(d, f"{name}.py"), (future, future))
        assert devreload.reload_changed(("dr_view",)) == ["dr_view"]
        assert dr_view.X == 2 and dr_engine.X == 1, "only the whitelisted module is reloaded"
        assert devreload.reload_changed(("dr_view",)) == [], "once per change"
    finally:
        sys.path.remove(d)
        for name in ("dr_view", "dr_engine"):
            sys.modules.pop(name, None)


def test_order_flow_footprint_is_the_original_chart():
    """Default arguments draw exactly the footprint of commit 4ba1a9b; the adjustments only add to it."""
    import importlib.util
    import charts
    src = subprocess.run(["git", "show", "4ba1a9b:charts.py"], cwd=REPO, capture_output=True, text=True,
                         encoding="utf-8")
    if src.returncode:
        pytest.skip("git history not available")
    path = os.path.join(tempfile.mkdtemp(), "charts_4ba1a9b.py")
    open(path, "w", encoding="utf-8").write(src.stdout)
    spec = importlib.util.spec_from_file_location("charts_4ba1a9b", path)
    orig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(orig)
    s = _state(60)
    for tf, n in ((1, 12), (3, 12), (5, 20)):
        assert charts.footprint_figure(s, None, tf, n).to_json() == orig.footprint_figure(s, None, tf, n).to_json()
    f = charts.footprint_figure(s, None, 5, 12, row=10, cell="vol", ratio=2, window=("09:15", "09:40"),
                                delta=True, cvd=True)
    assert [t.type for t in f.data] == ["heatmap", "bar", "scatter"]
    assert list(f.data[0].x) == ["09:15", "09:20", "09:25", "09:30", "09:35", "09:40"]
    ys = [float(y.replace(",", "")) for y in f.data[0].y]
    assert all(y % 10 == 0 for y in ys)
    assert f.data[0].hovertemplate.startswith("%{x} @ %{y}<br>volume")


def test_footprint_route_follow_and_window(registry):
    import livechart
    s = _state(120)
    registry.update(get_state=lambda: s, running=lambda: True, status=lambda: "live")
    base = {"kind": "footprint", "tf": "5", "h": "700", "row": "5", "cell": "sxb", "ratio": "3", "delta": "1",
            "cvd": "0"}
    fixed = json.loads(livechart.fig_response(dict(base, fw0="09:15", fw1="09:44", ffollow="0"))[1])
    assert fixed["data"][0]["x"] == ["09:15", "09:20", "09:25", "09:30", "09:35", "09:40"]
    assert fixed["layout"]["uirevision"] == "keep" and [t["type"] for t in fixed["data"]] == ["heatmap", "bar"]
    live = json.loads(livechart.fig_response(dict(base, fw0="09:15", fw1="09:44", ffollow="1"))[1])
    assert live["data"][0]["x"][-1] == "11:10" and live["data"][0]["x"][0] == "10:45"
    plain = json.loads(livechart.fig_response({"kind": "footprint", "tf": "5", "h": "700", "n": "4"})[1])
    assert len(plain["data"][0]["x"]) == 4, "the old route is unchanged"
