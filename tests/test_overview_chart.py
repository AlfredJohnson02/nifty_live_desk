"""Overview "Live chart" (candle_chart.py) = the Session replay chart on today's LIVE data:
  * candles from 09:15 (backfill + live; the forming candle last and updating), VWAP, opening range band, today's
    entry ▲▼ / exit ● markers, VOLUME BARS in a second row sharing the x-axis (green / red by candle direction);
    no key-level lines, no side volume profile, no separate profile section;
  * desk started at 09:15 (Start) and restarted mid-session (resume: restore + catch-up replay from 09:15) both
    give candles from 09:15;
  * time window + Follow live; the self-updating component is the same element on every refresh (zoom kept);
  * the chart server answers /fig?kind=session, and a server left running by OLDER code in the same process (the
    root cause of the empty chart: it didn't know kind=session) is replaced automatically;
  * no unnamed trace / shape reaches the legend; Session replay keeps its figure and keys;
  * desk stopped: the last saved session with "Market closed – last session".
Run:  python -m pytest tests/test_overview_chart.py -q"""
import json
import os
import socket
import sys
import tempfile
import threading
import urllib.request
from datetime import datetime, time as dtime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import candle_chart as CC  # noqa: E402
import strategy_charts as SC  # noqa: E402

DAY = "2026-12-04"


def _candles(n=40, start=555):
    out = []
    for k in range(n):
        m = start + k
        p = 25800 + (k % 9) * 4
        out.append({"t": f"{m // 60:02d}:{m % 60:02d}", "o": p, "h": p + 6, "l": p - 6, "c": p + (2 if k % 2 else -2),
                    "v": 1000 + k, "pv": (p + 1) * (1000 + k)})
    return out


def _state(n=40):
    c = _candles(n)
    closed = {"id": "A1", "symbol": "NIFTY 25800 CE", "side": "CE", "opened": "09:20", "opened_s": "09:20:05",
              "closed": "09:31:10", "exit": 160.0, "entry": 150.0, "status": "TARGET", "net": 1200.0,
              "fut_entry": c[5]["c"], "fut_exit": c[16]["c"], "lots": 2, "capital_used": 19500.0}
    open_ = {"id": "A2", "symbol": "NIFTY 25850 PE", "side": "PE", "opened": "09:40", "opened_s": "09:40:00",
             "closed": None, "exit": None, "entry": 120.0, "status": "OPEN", "net": -300.0,
             "fut_entry": c[25]["c"], "fut_exit": None, "lots": 1, "capital_used": 7800.0}
    return {"time_ist": f"{DAY} 09:55:10", "session_date": DAY, "source": "Simulator", "candles": c,
            "trades": [closed], "open_trade": open_}


def test_live_figure_candles_vwap_or_markers_volume():
    s = _state()
    fig = CC.live_figure(s, 440, 3)
    names = [t.name for t in fig.data]
    assert names == ["futures", "VWAP", "volume", "entry", "exit"]
    candles, vol = fig.data[0], fig.data[2]
    assert candles.x[0] == "09:15" and candles.x[-1] == "09:54"                  # 09:15 -> the forming candle
    assert vol.type == "bar" and vol.xaxis == "x2" and vol.yaxis == "y2" and list(vol.x) == list(candles.x)
    up = [c >= o for o, c in zip(candles.open, candles.close)]
    assert list(vol.marker.color) == [SC.GREEN if u else SC.RED for u in up]
    assert fig.layout.xaxis.matches == "x2" or fig.layout.xaxis2.matches == "x"   # one shared x-axis
    assert len(fig.data[3].x) == 2 and len(fig.data[4].x) == 1                    # open trade: entry only
    assert list(fig.data[3].marker.symbol) == ["triangle-up", "triangle-down"]
    assert len(fig.layout.shapes) == 3 and not fig.layout.annotations              # OR band + 2 lines, no levels
    s2 = json.loads(json.dumps(s))
    s2["candles"][-1].update(c=26000.0, h=26000.0)                                # the forming candle ticks
    assert CC.live_figure(s2, 440, 1).data[0].close[-1] == 26000.0
    assert CC.live_figure({"candles": []}) is None


def test_no_unnamed_legend_entries_live_and_replay():
    s = _state()
    for fig in (CC.live_figure(s, 440, 1), SC.session_figure(CC.live_candles(s), CC.live_trades(s), tf=5)):
        for t in fig.data:
            assert t.showlegend is False or (t.showlegend and t.name), (t.type, t.name, t.showlegend)
        assert all(sh.showlegend is False and sh.name for sh in fig.layout.shapes)


def test_window_and_follow_live():
    c = _candles(120)                                                             # 09:15 .. 11:14
    assert CC.window_for(c, "09:15", "15:30", True) == ("09:15", "11:14")        # whole day so far
    assert CC.window_for(c, "10:00", "10:30", True) == ("10:44", "11:14")        # same width, ends live
    assert CC.window_for(c, "10:00", "10:30", False) == ("10:00", "10:30")
    fig = CC.figure(c, [], 1, 440, "10:00", "10:30", False)
    i0 = list(fig.data[0].x).index("10:00")
    assert tuple(fig.layout.xaxis.range or fig.layout.xaxis2.range) == (i0 - 0.5, i0 + 30.5)
    lo, hi = fig.layout.yaxis.range
    vis = c[i0:i0 + 31]
    assert lo < min(x["l"] for x in vis) and hi > max(x["h"] for x in vis)
    assert len(fig.data[0].x) == 120, "all candles kept: pan back to the open"


def _run_collector(data_dir, start, stop_at):
    import collector as C
    col = C.Collector()
    col.data_dir = data_dir
    col.note = lambda m: None
    col._gen += 1
    col._run_sim(speed=1e9, seed=11, gen=col._gen, stop=threading.Event(), start_at=start, stop_at=stop_at)
    assert col.error is None, col.error
    return col


def test_start_and_resume_paths_give_candles_from_0915():
    import feeds
    day = feeds.today_ist()
    at = lambda hhmm: datetime.combine(day, datetime.strptime(hhmm, "%H:%M").time())
    d = tempfile.mkdtemp()
    started = _run_collector(d, dtime(9, 15), at("09:40"))                      # Start at the open
    f = CC.live_figure(started.state, 440, 3)
    assert f.data[0].x[0] == "09:15" and f.data[0].x[-1] >= "09:36" and sum(f.data[2].y) > 0
    resumed = _run_collector(d, dtime(9, 46), at("09:46"))                       # restart: restore + replay
    f = CC.live_figure(resumed.state, 440, 3)
    assert f.data[0].x[0] == "09:15" and f.data[0].x[-1] >= "09:39", list(f.data[0].x)
    fut = resumed.state["candles"][-1]["c"]
    assert abs(f.data[0].close[-1] - fut) < 1e-6 and abs(fut - resumed.state["spot"]) > 20   # futures, not spot


def _free_port():
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        return so.getsockname()[1]


def test_server_serves_session_and_replaces_a_stale_server():
    import livechart
    from http.server import BaseHTTPRequestHandler
    reg = livechart._registry()
    saved, old_port = dict(reg), livechart.PORT
    try:
        port = livechart.PORT = _free_port()
        old = livechart._ExclusiveServer(("127.0.0.1", port), BaseHTTPRequestHandler)   # "older code": no version
        threading.Thread(target=old.serve_forever, daemon=True).start()
        s = _state()
        reg.update(server=old, get_state=lambda: s, running=lambda: True, status=lambda: "live")
        import streamlit.components.v1 as components
        orig, calls = components.html, []
        components.html = lambda html, height: calls.append(html)
        try:
            livechart.render(440, 5, False, 5, 0, kind="session", extra="w0=09:15&w1=15:30&follow=1")
        finally:
            components.html = orig
        srv = reg["server"]
        assert srv is not old and srv.version == livechart.SERVER_VERSION, "stale server replaced"
        get = lambda q: json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/fig?{q}", timeout=10).read())
        f = get("kind=session&flow=0&tf=5&n=0&h=500&w0=09:15&w1=15:30&follow=1")
        assert [t.get("name") for t in f["data"]] == ["futures", "VWAP", "volume", "entry", "exit"]
        assert f["layout"]["uirevision"] == "keep" and f["data"][0]["x"][0] == "09:15" and len(f["data"][0]["x"]) == 8
        s["candles"] = []
        assert get("kind=session&tf=5") is None                                   # before the first candle
        srv.shutdown()
        srv.server_close()
    finally:
        livechart.PORT = old_port
        reg.clear()
        reg.update(saved)


def test_component_same_on_refresh_new_on_settings():
    import livechart
    import streamlit.components.v1 as components
    calls = []
    orig = components.html
    try:
        components.html = lambda html, height: calls.append(html)
        for tf, ex in ((3, "w0=09:15&w1=15:30&follow=1"), (3, "w0=09:15&w1=15:30&follow=1"),
                       (15, "w0=09:15&w1=15:30&follow=1"), (3, "w0=10:00&w1=11:00&follow=0")):
            livechart.render(440, 5, False, tf, 0, kind="session", extra=ex)
    finally:
        components.html = orig
    assert calls[0] == calls[1], "same settings -> identical element: Streamlit keeps it, the chart keeps its zoom"
    assert "tf=15" in calls[2] and "w0=10:00&w1=11:00&follow=0" in calls[3]


def _app(body):
    from streamlit.testing.v1 import AppTest
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(tempfile.mkdtemp(), "app.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(f"import sys\nsys.path.insert(0, {repo!r})\nimport streamlit as st\n{body}\n")
    at = AppTest.from_file(script, default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_overview_controls_live_and_closed_fallback():
    s = _state()
    at = _app(f"import json, candle_chart\ncandle_chart.render_overview(json.loads({json.dumps(s)!r}), 'live', "
              f"{tempfile.mkdtemp()!r}, 440, 5)")
    assert at.select_slider(key="ov_chart_tf").value == 3
    assert at.slider(key="ov_chart_window").value == (dtime(9, 15), dtime(15, 30))
    assert at.toggle(key="ov_chart_follow").value is True
    assert not any("Market closed" in m.value for m in at.markdown) and not at.get("plotly_chart")
    d = tempfile.mkdtemp()                                                        # desk stopped: last saved session
    folder = os.path.join(d, "session", DAY)
    os.makedirs(folder)
    with open(os.path.join(folder, "futures_1m.csv"), "w", encoding="utf-8") as f:
        f.write("time,o,h,l,c,volume,pv\n" + "".join(f"{c['t']},{c['o']},{c['h']},{c['l']},{c['c']},{c['v']},"
                                                     f"{c['pv']}\n" for c in _candles(30)))
    at = _app(f"import candle_chart\ncandle_chart.render_overview(None, 'stopped', {d!r}, 440, 5)")
    assert any("Market closed – last session (Fri 4 Dec 2026)" in m.value for m in at.markdown)
    charts = at.get("plotly_chart")
    assert len(charts) == 1, "one chart: no separate volume profile"
    spec = json.loads(charts[0].proto.spec)
    assert spec["data"][0]["x"][0] == "09:15" and [t.get("name") for t in spec["data"]] == ["futures", "VWAP", "volume"]
    at.select_slider(key="ov_chart_tf").set_value(15).run()
    assert len(json.loads(at.get("plotly_chart")[0].proto.spec)["data"][0]["x"]) == 2
    at.toggle(key="ov_chart_follow").set_value(False).run()
    at.slider(key="ov_chart_window").set_value((dtime(9, 15), dtime(9, 30))).run()
    assert not at.exception and json.loads(at.get("plotly_chart")[0].proto.spec)["layout"]["xaxis"]["range"] == [-0.5, 1.5]
    e = _app(f"import candle_chart\ncandle_chart.render_overview(None, 'stopped', {tempfile.mkdtemp()!r})")
    assert any("No futures candles yet" in x.value for x in e.info)


def test_session_replay_unchanged():
    from test_trades_core import data_dir
    d = data_dir()
    at = _app(f"from datetime import date\nimport trades_history_view\n"
              f"trades_history_view.render({d!r}, today=date(2026, 12, 5))")
    assert at.select_slider(key="th_day_tf").value == 5
    ch = [c for c in at.get("plotly_chart") if c.proto.id.endswith("th_day_replay")]
    assert ch and "volume" not in [t.get("name") for t in json.loads(ch[0].proto.spec)["data"]]
    s = _state()
    fig = SC.session_figure(CC.live_candles(s), CC.live_trades(s), tf=5, height=440)
    assert [t.name for t in fig.data] == ["futures", "VWAP", "entry", "exit"] and "xaxis2" not in fig.layout


def test_old_modules_in_a_running_app_are_reloaded():
    """The reported error: an app running since before the update still had the OLD livechart.render (no `extra`)
    and the OLD session_figure (no `volume`) loaded, while candle_chart.py was new -> TypeError. render_overview
    reloads them first."""
    s = _state()
    body = f"""
import json, livechart, strategy_charts, candle_chart
reg = livechart._registry()
reg.update(get_state=None, server=None)          # no server started from this test
def render(height, every, flow, tf, n_candles, kind="price"):   # the old signature
    raise AssertionError("old render called")
def session_figure(candles, trades, tf=1, height=420, or_range=None):
    raise AssertionError("old session_figure called")
livechart.render, strategy_charts.session_figure = render, session_figure
candle_chart.render_overview(json.loads({json.dumps(s)!r}), 'live', None, 440, 5)
import inspect
st.write("extra" in inspect.signature(livechart.render).parameters,
         "volume" in inspect.signature(strategy_charts.session_figure).parameters)
"""
    at = _app(body)
    assert "True True" in " ".join(m.value for m in at.markdown) or not at.exception
    assert at.select_slider(key="ov_chart_tf").value == 3
