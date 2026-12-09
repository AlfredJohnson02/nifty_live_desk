"""The live "Trade Triggers" tab on the history dashboard, for today only (triggers_view + history_dashboard):
  * trigger_trades.live_frame: today's taken trades (open + closed), open trades carry the live P&L, trigger =
    strategy + side, strategy kept, skipped / shadow / simulator rows dropped;
  * the Today KPIs match the engine's own day report (net, closed trades, wins, losses);
  * the tab renders: highlighted Today panel, cumulative P&L, P&L by trigger, strategy dashboard, the unchanged
    trades sections, the live chart (keys tt_live_*), and NO date filter / daily calendar;
  * no trades yet: the panel with zeros and "No trades yet today.";
  * the chart server marks the trigger trades (kind=session&who=triggers), the Overview keeps Engine A's;
  * cum_pnl_figure without the new arguments is unchanged (History / Trades & Claude).
Run:  python -m pytest tests/test_trigger_live.py -q"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trades_charts as TCH  # noqa: E402
import trades_core as TC  # noqa: E402
import trigger_trades as TT  # noqa: E402
from test_history import sig  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY = "2026-12-04"


def _records():
    win = sig(DAY, "10:05", "S5 VWAP reclaim/loss", side="PE", net=1500.0, charges=80.0, reason="TARGET 1:2",
              exit_hhmm="10:40")
    loss = sig(DAY, "11:00", "S8 CVD divergence", side="CE", net=-600.0, charges=80.0, reason="STOP LOSS",
               exit_hhmm="11:20")
    win2 = sig(DAY, "11:30", "S5 VWAP reclaim/loss", side="CE", net=900.0, charges=80.0, reason="TARGET 1:2",
               exit_hhmm="12:05")
    op = sig(DAY, "12:30", "S9 Absorption", side="CE", status="ACTIVE")
    skipped = sig(DAY, "10:30", "S7 OI wall break", status="SKIPPED", skip="max trades")
    shadow = sig(DAY, "10:35", "S7 OI wall break", status="EXITED", shadow=True, net=700.0, reason="TARGET 1:2")
    stray = sig(DAY, "13:00", "S4 VWAP pullback", net=99999.0, reason="TARGET 1:2")
    stray["session"] = "SIM-3"
    for r, fe, fx in ((win, 25800.0, 25760.0), (loss, 25790.0, 25770.0), (win2, 25780.0, 25810.0),
                      (op, 25805.0, None)):
        r["fut_entry"] = fe
        if fx is not None:
            r["exit_fut"] = fx
    return [win, loss, win2, op, skipped, shadow, stray], [dict(op, pnl_now=420.0, premium_now=158.0)]


def test_live_frame_today_trades():
    recs, opens = _records()
    df = TT.live_frame(recs, opens)
    assert len(df) == 4, df[["opened", "trigger"]]                       # no skipped, shadow or SIM rows
    assert 99999 not in list(df["net"]) and 700 not in list(df["net"])
    o = df[df["closed"].isna()].iloc[0]
    assert o["net"] == 420.0 and o["ltp"] == 158.0 and o["strategy"] == "S9 Absorption"
    assert set(df["trigger"]) == {"S5 VWAP reclaim/loss · PE", "S8 CVD divergence · CE",
                                  "S5 VWAP reclaim/loss · CE", "S9 Absorption · CE"}
    k = TC.live_kpis(df)
    assert (k["realised"], k["unrealised"], k["net_total"]) == (1800.0, 420.0, 2220.0)
    assert (k["trades"], k["wins"], k["losses"], k["open_positions"]) == (3, 2, 1, 1)
    assert TT.live_frame([], []).empty and "strategy" in TT.live_frame([], []).columns


def test_kpis_match_the_engine_report():
    import paper_results as PR
    import triggers as T
    recs, opens = _records()
    real = [r for r in recs if not str(r.get("session")).startswith("SIM")]
    rep = PR.day_report(real, T.TriggerConfig())
    k = TC.live_kpis(TT.live_frame(recs, opens))
    assert abs(rep["net"] - k["realised"]) < 0.01
    assert (rep["closed"], rep["wins"], rep["open"]) == (k["trades"], k["wins"], k["open_positions"])


def test_group_detail_per_strategy():
    recs, opens = _records()
    g = TC.group_detail(TT.live_frame(recs, opens), "strategy").set_index("strategy")
    s5 = g.loc["S5 VWAP reclaim/loss"]
    assert (s5["trades"], s5["wins"], s5["net"], s5["avg_win"], s5["capital"]) == (2, 2, 2400.0, 1200.0, 100000.0)
    assert g.loc["S8 CVD divergence", "avg_loss"] == -600.0
    assert g.loc["S9 Absorption", "trades"] == 0 and g.loc["S9 Absorption", "capital"] == 50000.0   # open only


def _state(signals, opens, n=60):
    signals = [dict(g, card=f"card {g['id']}") for g in signals]         # the bridge publishes a trade card
    candles = []
    for i in range(n):
        m = 555 + i
        p = 25800 + (i % 7) - 3
        candles.append({"t": f"{m // 60:02d}:{m % 60:02d}", "o": p, "h": p + 4, "l": p - 4, "c": p + 1, "v": 1000,
                        "pv": (p + 1) * 1000})
    return {"time_ist": f"{DAY} 12:40:00", "session_date": DAY, "source": "UPSTOX LIVE", "candles": candles,
            "triggers": {"day": DAY, "signals": signals, "open_trades": opens, "fut": 25801.0, "spot": 25700.0,
                         "basis": 101.0, "basis_raw": 101.0, "bars_5m": 12, "levels": [], "config": {}, "journal": os.path.join(tempfile.mkdtemp(),
                                                                                             "j.jsonl")}}


_APP = """
import sys, json
sys.path.insert(0, {repo!r})
import streamlit as st
import collapse, history_view, triggers_view
collapse.PREFS_PATH = {prefs!r}                   # never the real data/ui_prefs.json
history_view.inject_css()
s = json.load(open({state!r}, encoding="utf-8"))
triggers_view.render(s, lambda df, **k: st.dataframe(df), None, data_dir={data!r}, status="live", chart_h=400,
                     every=5)
"""


def _run(state):
    from streamlit.testing.v1 import AppTest
    import paper_results as PR
    import triggers as T
    d = tempfile.mkdtemp()
    tr = state["triggers"]
    tr["report_today"] = PR.day_report(tr["signals"], T.TriggerConfig())
    p = os.path.join(d, "state.json")
    json.dump(state, open(p, "w", encoding="utf-8"))
    script = os.path.join(d, "app.py")
    open(script, "w", encoding="utf-8").write(_APP.format(repo=REPO, state=p, data=d,
                                                                       prefs=os.path.join(d, "ui_prefs.json")))
    return AppTest.from_file(script, default_timeout=120).run()


def test_tab_renders_today_dashboard():
    recs, opens = _records()
    at = _run(_state([r for r in recs if r.get("session") != "SIM-3"], opens))
    assert not at.exception, [e.value for e in at.exception]
    md = " ".join(m.value for m in at.markdown)
    assert "class='tt-today'" in md and "Today – " in md and "December 2026" in md
    assert "+₹2,220" in md and "+₹1,800" in md and "+₹420" in md                  # net, realised, unrealised
    for h in ("Cumulative net P&amp;L today", "P&amp;L by trigger", "Strategy dashboard"):
        assert h in md, h
    keys = set(at.session_state.filtered_state)
    assert {"tt_live_chart_tf", "tt_live_chart_window", "tt_live_chart_follow"} <= keys
    assert not any(k.startswith(("tt_live_quick", "tt_live_cal", "tt_live_month", "tt_live_day", "th_", "tt_hist"))
                   for k in keys), "no date filter / calendar / drill-down, no History keys"
    assert any("Download today's trades" in b.proto.label for b in at.get("download_button"))   # trades table + CSV
    assert at.selectbox(key="trig_pick") is not None                              # trade cards, as before
    assert len(at.get("iframe")) == 1                                             # the live chart


def test_no_trades_yet_today():
    at = _run(_state([], []))
    assert not at.exception, [e.value for e in at.exception]
    md = " ".join(m.value for m in at.markdown)
    assert "class='tt-today'" in md and "No trades yet today." in md and "₹0" in md
    assert any("No trades yet today" in i.value for i in at.info)


def test_chart_server_marks_trigger_trades():
    import livechart
    recs, opens = _records()
    s = _state(recs, opens)
    reg = livechart._registry()
    saved = dict(reg)
    try:
        reg.update(get_state=lambda: s, running=lambda: True, status=lambda: "live")
        q = {"kind": "session", "tf": "1", "h": "400", "w0": "09:15", "w1": "15:30", "follow": "0"}
        trig = json.loads(livechart.fig_response(dict(q, who="triggers"))[1])
        eng = json.loads(livechart.fig_response(q)[1])
    finally:
        reg.clear()
        reg.update(saved)
    entry = next(t for t in trig["data"] if t.get("name") == "entry")
    assert sorted(entry["y"]) == [25780.0, 25790.0, 25800.0, 25805.0]            # the 4 real trades' futures entries
    assert not any(t.get("name") == "entry" for t in eng["data"]), "Overview: Engine A trades (none here)"


def test_cum_pnl_figure_defaults_unchanged():
    recs, opens = _records()
    df = TT.live_frame(recs, opens)
    cl = TC.closed_only(df)
    plain = TCH.cum_pnl_figure(cl)
    hv = plain.data[1].hovertext[0]
    assert "Trigger" not in hv and "strike" not in hv and hv.startswith("<b>Fri 4 Dec 2026 10:40</b><br>NIFTY 26000 PE · PE<br>")
    rich = TCH.cum_pnl_figure(cl, extra_cols=(("trigger", "Trigger"), ("strategy", "Strategy")))
    assert "Trigger: S5 VWAP reclaim/loss · PE" in rich.data[1].hovertext[0] and "strike 26,000" in rich.data[1].hovertext[0]
    only_open = TCH.cum_pnl_figure(cl.iloc[0:0], unrealised=420.0, now="12:40:00", day=DAY)
    assert len(only_open.data) == 1 and only_open.data[0].y[0] == 420.0
