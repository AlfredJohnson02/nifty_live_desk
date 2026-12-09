"""The Volume Footprint's "is the desk running + its data" (livechart.desk) and the resume path:
  * after a RESTART (restore + catch-up replay of 09:15 onwards) the footprint starts at 09:15, in 5-min bars with
    5-point rows, built from Nifty FUTURES, with a debug line (source, instrument, ticks, last tick, candles);
  * a chart server in another process (its own collector stopped) serves the running desk through data/desk.lock +
    data/live_state.json; a stale lock or an old file means "stopped";
  * port 8502 can't be bound twice (Windows SO_REUSEADDR let a second app copy answer for the wrong desk).
Run:  python -m pytest tests/test_footprint_desk.py -q"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
from datetime import datetime, time as dtime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import collector as C  # noqa: E402
import feeds  # noqa: E402
import footprint_chart as FC  # noqa: E402
import livechart as LC  # noqa: E402
import paths as P  # noqa: E402


def _run(data_dir, seed, start, stop_at):
    col = C.Collector()
    col.data_dir = data_dir
    col.note = lambda m: None
    col._gen += 1
    col._run_sim(speed=1e9, seed=seed, gen=col._gen, stop=threading.Event(), start_at=start, stop_at=stop_at)
    assert col.error is None, col.error
    return col


@pytest.fixture(scope="module")
def resumed():
    """09:15-09:44 live, stopped, then restarted at 09:46: the restart restores the saved minutes and replays them."""
    day = feeds.today_ist()
    at = lambda hhmm: datetime.combine(day, datetime.strptime(hhmm, "%H:%M").time())
    d = tempfile.mkdtemp()
    _run(d, 11, dtime(9, 15), at("09:44"))
    col = _run(d, 11, dtime(9, 46), at("09:46"))
    return d, col


@pytest.fixture
def registry():
    reg = LC._registry()
    saved = dict(reg)
    yield reg
    reg.update(saved)


def test_resumed_desk_footprint_starts_at_0915(resumed):
    _, col = resumed
    s = col.state
    assert s and s["desk"]["pid"] == os.getpid() and s["desk"]["instrument"].startswith("Simulator Nifty futures")
    d = json.loads(FC.payload(s, {"tf": "5", "row": "5"}, running=True, origin="test", status="simulating"))
    assert d["status"] == "ok"
    t = d["bars"]["t"]
    assert t[0] == "09:15" and t[-1] >= "09:40", t
    assert all(int(x[3:]) % 5 == 0 for x in t)                         # 5-min bars
    assert all(abs(y / 5 - round(y / 5)) < 1e-6 for y in d["cells"]["y"])   # 5-point rows
    # built from the FUTURES (spot + basis, with volume), not the index
    fut_close = s["candles"][-1]["c"]
    assert abs(d["bars"]["c"][-1] - fut_close) < 6 and abs(fut_close - s["spot"]) > 20
    assert sum(d["bars"]["buy"]) + sum(d["bars"]["sell"]) > 0
    g = d["debug"]
    assert g["flow_bars"] >= 30 and g["candles"] >= 30 and g["last_tick"] and g["instrument"].startswith("Simulator")


def test_shared_desk_from_another_process(resumed, registry):
    data, col = resumed
    foreign = os.getppid()                                    # a live pid that is not this process
    assert P.pid_alive(foreign)
    st = json.load(open(os.path.join(data, "live_state.json"), encoding="utf-8"))   # published by the collector
    assert st["desk"]["pid"] == os.getpid()
    st["desk"]["pid"] = foreign
    json.dump(st, open(os.path.join(data, "live_state.json"), "w", encoding="utf-8"))
    json.dump({"pid": foreign, "what": "collector"}, open(P.lock_path(data), "w", encoding="utf-8"))
    registry.update(get_state=lambda: None, running=lambda: False, status=lambda: "stopped")   # this app: stopped

    s, run, status, origin = LC.desk(data)
    assert run and s["time_ist"] == st["time_ist"] and "another app window" in origin
    body = json.loads(FC.payload(s, {"tf": "5", "row": "5"}, running=run, origin=origin, status=status))
    assert body["status"] == "ok" and body["bars"]["t"][0] == "09:15" and "another" in body["debug"]["origin"]

    old = time.time() - LC.SHARED_MAX_AGE - 30                # an old file: not running
    os.utime(os.path.join(data, "live_state.json"), (old, old))
    assert LC.desk(data)[1] is False
    os.utime(os.path.join(data, "live_state.json"), None)
    json.dump({"pid": 999999, "what": "collector"}, open(P.lock_path(data), "w", encoding="utf-8"))   # stale lock
    s2, run2, _, _ = LC.desk(data)
    assert run2 is False
    stopped = json.loads(FC.payload(s2, {}, running=run2, origin="this app", status="stopped"))
    assert stopped["status"] == "stopped" and stopped["debug"]["status"] == "stopped"
    os.remove(P.lock_path(data))


def test_own_collector_wins(registry):
    s = {"time_ist": "2026-12-07 09:44:00", "flow": {"bars": []}, "candles": []}
    registry.update(get_state=lambda: s, running=lambda: True, status=lambda: "live")
    got, run, status, origin = LC.desk(tempfile.mkdtemp())
    assert got is s and run and status == "live" and "this app" in origin
    assert json.loads(FC.payload(None, {}, running=True))["status"] == "waiting"


def test_port_cannot_be_bound_twice():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    from http.server import BaseHTTPRequestHandler
    a = LC._ExclusiveServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    try:
        with pytest.raises(OSError):
            LC._ExclusiveServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    finally:
        a.server_close()


def test_panel_messages():
    import footprint_view as FV
    h = FV.html(False, 600)
    assert "Start the desk to see live footprint" not in h
    assert "Desk stopped." in h and "Waiting for first ticks" in h and "fpdebug" in h
