"""Volume Footprint tab data (footprint_chart.py):
  * regrouping 1-min bars to 5 / 15 min and rows 5 -> 10 / 20 / 25 points keeps buy, sell and delta totals;
  * stacked imbalances and absorption are still flagged after regrouping;
  * today only: a bar of another day is excluded; estimated (catch-up) bars are flagged;
  * the /footprint.json body for a full simulated day at 1-min builds in under 1 s (and stays under 1 MB);
  * the chart server serves /footprint.json and the standalone /footprint page.
Run:  python -m pytest tests/test_footprint.py -q"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import footprint_chart as FC

DAY = "2026-12-04"


def bar(t, o, h, l, c, levels, est=False, day=DAY, f=False, cvd=0):
    buy = sum(v[0] for v in levels.values())
    sell = sum(v[1] for v in levels.values())
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "buy": buy, "sell": sell, "delta": buy - sell, "cvd": cvd,
            "est": est, "d": day, "f": f, "levels": {str(float(p)): v for p, v in levels.items()}}


def state(bars, time_ist=f"{DAY} 11:00:05", source="Simulator", candles=None, signals=None):
    return {"time_ist": time_ist, "source": source, "flow": {"bars": bars}, "candles": candles or [],
            "triggers": {"signals": signals or []}}


def _day_bars(n=60, start=555):
    out, cvd = [], 0
    for k in range(n):
        m = start + k
        p = 24000 + (k % 7) * 5
        lv = {p: [100 + k, 80], p + 5: [40, 60 + k % 5], p - 5: [k % 3, 30]}
        b = bar(f"{m // 60:02d}:{m % 60:02d}", p, p + 5, p - 5, p + (5 if k % 2 else -5), lv, cvd=cvd)
        cvd += b["delta"]
        b["cvd"] = cvd
        out.append(b)
    return out


def _totals(bars):
    return (sum(b["buy"] for b in bars), sum(b["sell"] for b in bars), sum(b["delta"] for b in bars))


def test_regroup_keeps_volume_and_delta():
    one = _day_bars(60)
    for tf in (5, 15):
        g = FC.regroup(one, tf)
        assert len(g) == 60 // tf
        assert _totals(g) == _totals(one)
        assert g[0]["t"] == "09:15" and g[1]["t"] == ("09:20" if tf == 5 else "09:30")
        assert g[-1]["cvd"] == one[-1]["cvd"], "CVD = the last minute's"
        lv = sum(v[0] + v[1] for b in g for v in b["levels"].values())
        assert lv == sum(v[0] + v[1] for b in one for v in b["levels"].values())


def test_row_size_aggregation_keeps_totals():
    one = _day_bars(30)
    for row in (10, 20, 25):
        for b in FC.regroup(one, 5):
            lv5, lvr = b["levels"], FC.rebucket(b["levels"], row)
            assert sum(v[0] for v in lvr.values()) == sum(v[0] for v in lv5.values())
            assert sum(v[1] for v in lvr.values()) == sum(v[1] for v in lv5.values())
            assert all(abs(p / row - round(p / row)) < 1e-9 for p in lvr), "rows start on multiples of the row size"
    d = FC.build(state(one), tf=5, row=20)
    assert sum(d["cells"]["b"]) == sum(b["buy"] for b in one) and sum(d["cells"]["s"]) == sum(b["sell"] for b in one)
    assert sum(d["profile"]["b"]) == sum(b["buy"] for b in one)


def test_stacked_imbalance_survives_regrouping():
    # five 1-min bars, each buy-heavy (4:1) at the same three adjacent levels -> the 5-min bar is too
    one = [bar(f"10:0{k}", 24000, 24015, 24000, 24010, {24000: [40, 10], 24005: [40, 10], 24010: [40, 10]})
           for k in range(5)]
    d = FC.build(state(one, f"{DAY} 10:06:00"), tf=5, row=5, ratio=3)
    c = d["cells"]
    assert d["bars"]["t"] == ["10:00"]
    assert c["imb"] == [1, 1, 1] and c["stk"] == [1, 1, 1]
    d4 = FC.build(state(one, f"{DAY} 10:06:00"), tf=5, row=5, ratio=4)
    assert d4["cells"]["imb"] == [1, 1, 1], "exactly 4x still counts at ratio 4"
    d5 = FC.build(state(one, f"{DAY} 10:06:00"), tf=5, row=10, ratio=3)
    assert all(x == 1 for x in d5["cells"]["imb"]) and d5["cells"]["stk"] == [0, 0], "2 rows of 10 are not a stack of 3"


def test_absorption_survives_regrouping():
    calm = [bar(f"10:{m:02d}", 24000, 24010, 23990, 24005, {24000: [50, 50]}) for m in range(0, 20)]
    # 10:20-10:24: sellers hit hard (delta -60%) but price closes up with a small body -> BUY absorption
    heavy = [bar(f"10:2{k}", 24000 + (k == 0) * 0, 24010, 23990, 24001 if k == 4 else 24000,
                 {24000: [40, 160]}) for k in range(5)]
    d = FC.build(state(calm + heavy, f"{DAY} 10:26:00"), tf=5)
    assert d["bars"]["t"][-1] == "10:20"
    assert d["bars"]["abs"][-1] == "B", d["bars"]["abs"]
    assert set(d["bars"]["abs"][:-1]) == {""}


def test_today_only_and_estimated_flag():
    one = _day_bars(10)
    old = bar("10:30", 1, 1, 1, 1, {1: [999, 0]}, day="2026-12-03")         # yesterday's bar
    one[2]["est"] = True                                                     # rebuilt by the resume catch-up
    early = bar("09:05", 1, 1, 1, 1, {1: [5, 0]})                            # pre-open
    d = FC.build(state(one + [old, early], f"{DAY} 09:30:00"), tf=1)
    assert "10:30" not in d["bars"]["t"] and "09:05" not in d["bars"]["t"] and len(d["bars"]["t"]) == 10
    assert 1.0 not in d["cells"]["y"]
    assert d["bars"]["est"][2] == 1 and sum(d["bars"]["est"]) == 1
    assert d["day"] == DAY and not d["closed"]
    later = FC.build(state(one, f"{DAY} 16:10:00", source="Upstox (last session 2026-12-04, closed)"), tf=5)
    assert later["closed"], "after hours: banner 'Market closed: showing <date>'"


def test_forming_bar_and_trades():
    one = _day_bars(12)
    one[-1]["f"] = True
    sig = [{"status": "EXITED", "shadow": False, "direction": "LONG", "created": f"{DAY}T09:17:00", "fut_entry": 24010,
            "exit_time": f"{DAY}T09:24:00", "exit_fut": 24030, "strategy": "S1 ORB", "exit_reason": "TARGET 1:2",
            "net_pnl": 1200.0},
           {"status": "SKIPPED", "shadow": True, "direction": "SHORT", "created": f"{DAY}T09:18:00", "fut_entry": 1}]
    d = FC.build(state(one, f"{DAY} 09:27:10", signals=sig), tf=5)
    assert d["forming"] == len(d["bars"]["t"]) - 1
    assert [(t["kind"], t["i"]) for t in d["trades"]] == [("entry", 0), ("exit", 1)], "skipped / shadow not drawn"


def test_payload_status_and_cache():
    stopped, waiting = json.loads(FC.payload(None, {}, running=False)), json.loads(FC.payload(None, {}, running=True))
    assert stopped["status"] == "stopped" and "debug" in stopped      # + the panel's debug line
    assert waiting["status"] == "waiting" and "debug" in waiting
    s = state(_day_bars(20))
    a = FC.payload(s, {"tf": "5"})
    assert FC.payload(s, {"tf": "5"}) is a, "same poll: served from the cache"
    assert json.loads(a)["status"] == "ok"


def _sim_day_state():
    import feeds
    import resume as R
    import session_store as SS
    import state as STATE
    from alerts import Alerter
    from config import Config
    from datetime import date
    from strategy import LiveStrategy
    cfg = Config()
    cfg.alerts.dry_run = True
    agg = R.MinuteAggregator(5.0)
    for ev in feeds.SimulatedFeed(cfg.strategy, seed=11, day=date(2026, 12, 2)):
        agg.add(ev)
    minutes = SS.merge_minutes({}, agg.finish())
    strat = LiveStrategy(cfg.strategy, Alerter(cfg.alerts, 65, quiet=True))
    R.catch_up(minutes, strat, None, None)
    fl = strat.flow
    bars = fl.bars + ([fl.cur] if fl.cur else [])
    return {"time_ist": "2026-12-02 15:29:00", "source": "Simulator",
            "flow": {"bars": STATE.flow_bar_rows(fl, bars, "2026-12-02")},
            "candles": [{"t": b.start, "o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": b.v} for b in strat.fut.candles]}


def test_full_sim_day_at_1_min_is_fast_and_small():
    s = _sim_day_state()
    assert len(s["flow"]["bars"]) > 300
    t0 = time.perf_counter()
    body = FC.payload(s, {"tf": "1", "row": "5"})
    took = time.perf_counter() - t0
    d = json.loads(body)
    assert d["status"] == "ok" and len(d["bars"]["t"]) > 300
    assert took < 1.0, f"built in {took:.2f}s"
    assert len(body) < 1_000_000, f"{len(body)} bytes"
    print(f"1-min full day: {len(d['bars']['t'])} bars, {len(d['cells']['i'])} cells, {len(body) / 1e3:.0f} kB, "
          f"{took * 1000:.0f} ms")


def test_chart_server_serves_footprint():
    """Start the real handler on a free port and fetch both routes."""
    import socket
    import urllib.request
    import livechart
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    reg = livechart._registry()
    saved = dict(reg)
    old_port = livechart.PORT
    try:
        reg.update(server=None)
        livechart.PORT = port
        s = state(_day_bars(30))
        livechart.start(lambda: s, running=lambda: True)
        srv = reg["server"]
        assert srv not in (None, "external")
        j = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/footprint.json?tf=5&row=10", timeout=10).read())
        assert j["status"] == "ok" and j["tf"] == 5 and j["row"] == 10
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/footprint", timeout=10).read().decode("utf-8")
        assert "Follow live" in page and 'src="/plotly.js"' in page and "Open in new window" not in page
        srv.shutdown()
        srv.server_close()
    finally:
        livechart.PORT = old_port
        reg.clear()
        reg.update(saved)
