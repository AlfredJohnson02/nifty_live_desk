"""Manual "Exit trade" of Trade Triggers paper trades (paper_exit.py, desk_commands.py, collector command loop,
triggers_view cards):
  * close_paper_trade closes ONE trade through the engine's own _exit at the given price: exit_time / exit_premium /
    fill / gross / charges / net, exit_reason "Manual exit", journal EXIT line; the other trades are untouched;
  * the desk's command loop (a real Collector thread on a temp folder): heartbeat, claims each command once, closes at
    the LIVE bid at execution, already closed -> skipped, never during a catch-up replay, expired commands not applied,
    another desk's trade left alone;
  * the page: Confirm waits for the desk's answer (toast), "pending" + answer on a later refresh, desk stopped ->
    closed directly in the journal (fallback), desk not responding -> nothing done, status line;
  * a restart restores the exit from the journal; the trades table / Excel / dashboard frame show "Manual exit";
  * session_figure marks manual exits with a yellow ✕ ("manual exit" legend), other charts unchanged;
  * the cards: "Exit trade" per card (key exit_<id>), Confirm exit @ ₹x / Cancel, one request per trade, toast after
    the desk's answer, disabled when the desk is not live.
Run:  python -m pytest tests/test_manual_exit.py -q"""
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import paper_exit as PX  # noqa: E402
import trades_core as TC  # noqa: E402
import triggers as T  # noqa: E402
import trigger_trades as TT  # noqa: E402
from test_history import sig  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import feeds  # noqa: E402
DAY = str(feeds.today_ist())                       # the tab exits only today's trades
NOW = datetime.fromisoformat(DAY + "T12:40:00")
STRIKES = ((25900, "PE"), (26000, "CE"), (26100, "CE"))


def _engine(d=None):
    d = d or tempfile.mkdtemp()
    e = T.TriggerEngine(T.TriggerConfig(), journal_path=os.path.join(d, "trade_triggers.jsonl"))
    e.session_key = "LIVE"
    recs = [sig(DAY, h, s, side=sd, status="ACTIVE") for h, s, sd in
            (("10:05", "S5 VWAP reclaim/loss", "PE"), ("11:00", "S8 CVD divergence", "CE"), ("12:30", "S9 Absorption", "CE"))]
    for r, (k, sd) in zip(recs, STRIKES):
        r.update(strike=k, side=sd, option=f"NIFTY {k} {sd}")
        r.update(fut_entry=25800.0, fut_stop=25780.0, fut_t1=25840.0, fut_t2=25860.0, spot_entry=25700.0,
                 spot_stop=25680.0, spot_t1=25740.0, basis=100.0)
    gs = [T.Signal.from_json(r) for r in recs]
    e.signals, e.open_trades = list(gs), list(gs)
    return e, gs, d


def _snap(now=NOW, bids=None):
    q = {(k, sd): T.OptionQuote(k, sd, ltp=b, bid=b) for (k, sd), b in zip(STRIKES, bids or ())}
    return T.Snapshot(now=now, fut=25810.0, spot=25700.0, bars=[], chain=T.ChainContext(spot=25700.0, quotes=q))


class Desk:
    """A real Collector command loop on a temp data folder, holding engine e (the LIVE trigger engine)."""
    def __init__(self, e, d, bids=(101.25, 95.5, 120.0), thread=True, replay=False):
        import threading
        import collector as C
        import trigger_bridge as TB
        self.col = C.Collector()
        self.col.data_dir = d
        b = TB.TriggerBridge(journal_path=e.journal_path, session_key="LIVE", note=lambda m: None)
        b.engine, b.replay, b.last_snap = e, replay, _snap(PX._now_ist(), bids)
        self.col.bridge, self.col.status = b, "live"
        self.stop = threading.Event()
        if thread:
            threading.Thread(target=self.col._command_loop, args=(self.col._gen, self.stop), daemon=True).start()
            import desk_commands as DC
            import time
            for _ in range(40):
                if DC.desks(d):
                    break
                time.sleep(0.05)

    def tick(self):
        import desk_commands as DC
        DC.beat(self.col._beat_info(), self.col.data_dir)
        self.col._handle_commands(DC)

    def close(self):
        self.stop.set()
        import time
        time.sleep(0.6)


def test_close_one_trade_at_the_price():
    e, gs, d = _engine()
    r = PX.close_paper_trade(e, _snap(), gs[1].id, 95.5)
    g = gs[1]
    assert r["ok"] and r["exit_price"] == 95.5 and g.status == "EXITED" and g.exit_reason == "Manual exit"
    assert g.exit_time == NOW and g.exit_premium == 95.5 and g.fill_exit == 95.5          # slippage 0 by default
    assert g.gross_pnl == round((95.5 - 150.0) * 325, 2) and g.net_pnl == round(g.gross_pnl - g.charges, 2)
    assert r["net"] == g.net_pnl
    assert [x.id for x in e.open_trades] == [gs[0].id, gs[2].id]                          # the others carry on
    assert gs[0].status == gs[2].status == "ACTIVE"
    last = json.loads(open(e.journal_path, encoding="utf-8").read().splitlines()[-1])
    assert last["event"] == "EXIT" and last["id"] == g.id and last["exit_reason"] == "Manual exit"
    assert PX.close_paper_trade(e, _snap(), g.id, 90.0)["status"] == "already closed"
    assert g.exit_premium == 95.5, "a second exit changes nothing"
    assert PX.close_paper_trade(e, _snap(), gs[0].id, None)["status"] == "no price"
    assert gs[0] in e.open_trades


def test_desk_command_loop():
    import desk_commands as DC
    e, gs, d = _engine()
    desk = Desk(e, d, bids=(101.0, 96.0, 119.0), thread=False)
    c1 = DC.submit("exit", gs[1].id, 95.5, PX.MANUAL, data_dir=d)
    assert DC.submit("exit", gs[1].id, 95.5, PX.MANUAL, data_dir=d) == c1, "a double click reuses the command"
    desk.tick()
    r = DC.get([c1], d)[c1]
    assert r["status"] == "done" and r["handler"].startswith("desk pid")
    g = gs[1]
    assert g.exit_premium == 96.0 and r["result"]["exit_price"] == 96.0, "the live bid at execution"
    assert r["result"]["shown"] == 95.5 and g.exit_reason == "Manual exit" and g.exit_time is not None
    assert r["result"]["net"] == g.net_pnl and g not in e.open_trades
    c2 = DC.submit("exit", g.id, 95.5, PX.MANUAL, data_dir=d)                          # again: never twice
    desk.tick()
    assert DC.get([c2], d)[c2]["status"] == "skipped" and g.exit_premium == 96.0
    other = DC.submit("exit", "20990101-0000-S1", 10.0, PX.MANUAL, data_dir=d)          # another desk's trade
    desk.tick()
    assert DC.get([other], d)[other]["status"] == "pending"
    desk.col.bridge.replay = True                                                      # catch-up: waits
    c3 = DC.submit("exit", gs[0].id, 101.0, PX.KILL, data_dir=d)
    desk.tick()
    assert DC.get([c3], d)[c3]["status"] == "pending" and gs[0] in e.open_trades
    desk.col.bridge.replay = False
    desk.tick()
    assert DC.get([c3], d)[c3]["status"] == "done" and gs[0].exit_reason == "Manual exit – kill switch"
    import sqlite3
    c4 = DC.submit("exit", gs[2].id, 120.0, PX.MANUAL, data_dir=d)
    with sqlite3.connect(DC.path(d)) as c:                                              # sent 5 min ago
        c.execute("UPDATE commands SET created=? WHERE id=?",
                  ((PX._now_ist() - timedelta(minutes=5)).isoformat(timespec="seconds"), c4))
    desk.tick()
    assert DC.get([c4], d)[c4]["status"] == "failed" and gs[2] in e.open_trades, "never applied late"
    info = DC.desks(d)[0]["info"]
    assert info["session"] == "LIVE" and info["open"] == [gs[2].id] and info["code"] == desk.col.CODE_VERSION


def test_journal_fallback_and_restart():
    e, gs, d = _engine()
    for g in gs:
        e._log("ENTRY", g)
    r = PX.close_from_journal(e.journal_path, gs[0].id, 101.25, PX.KILL)
    assert r["ok"] and r["exit_price"] == 101.25 and r["reason"] == "Manual exit – kill switch"
    assert PX.close_from_journal(e.journal_path, gs[0].id, 90.0)["status"] == "already closed"
    recs = [json.loads(l) for l in open(e.journal_path, encoding="utf-8")]
    e2 = T.TriggerEngine(T.TriggerConfig(), journal_path=None)
    e2.restore(recs, datetime.fromisoformat(max(x["logged_at"] for x in recs)) + timedelta(seconds=1))
    assert {g.id for g in e2.open_trades} == {gs[1].id, gs[2].id}, "the next desk start restores the exit"
    back = next(g for g in e2.signals if g.id == gs[0].id)
    assert back.exit_premium == 101.25 and back.exit_reason == "Manual exit – kill switch"


def test_restart_restores_manual_exit_and_reports_it():
    e, gs, d = _engine()
    for g in gs:                                                                       # entries in the journal
        e._log("ENTRY", g)
    PX.close_paper_trade(e, _snap(), gs[1].id, 95.5)
    recs = [json.loads(l) for l in open(e.journal_path, encoding="utf-8")]
    e2 = T.TriggerEngine(T.TriggerConfig(), journal_path=None)
    until = datetime.fromisoformat(max(r["logged_at"] for r in recs)) + timedelta(seconds=1)
    e2.restore(recs, until)
    assert {g.id for g in e2.open_trades} == {gs[0].id, gs[2].id}
    back = next(g for g in e2.signals if g.id == gs[1].id)
    assert back.status == "EXITED" and back.exit_reason == "Manual exit" and back.exit_premium == 95.5
    df = TT.live_frame([g.to_json() for g in e2.signals], [])
    row = df[df["id"] == gs[1].id].iloc[0]
    assert row["exit_reason"] == "Manual exit" and row["exit_price"] == 95.5 and row["net"] == gs[1].net_pnl
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(TC.to_excel(df, DAY, DAY)))
    vals = [c.value for r in wb["Trades"].iter_rows() for c in r]
    assert "Manual exit" in vals
    import paper_results as PR
    rows = PR.trade_rows([g.to_json() for g in e2.signals])
    assert any("Manual exit" in json.dumps(r, ensure_ascii=False) for r in rows)        # Today's trades table


def test_chart_marks_manual_exits():
    import strategy_charts as SC
    candles = [{"t": f"{9 + (15 + i) // 60:02d}:{(15 + i) % 60:02d}", "o": 25800, "h": 25805, "l": 25795, "c": 25801,
                "v": 10, "pv": 258010} for i in range(60)]
    base = {"opened": "09:20:00", "fut_entry": 25800.0, "side": "CE", "option": "NIFTY 26000 CE", "entry": 150.0,
            "lots": 5, "capital_used": 48750.0}
    normal = dict(base, closed="09:40:00", fut_exit=25820.0, net=1200.0, exit_reason="TARGET 1:2", exit_price=160.0)
    manual = dict(base, opened="09:45:00", closed="10:00:00", fut_exit=25790.0, net=-500.0,
                  exit_reason="Manual exit", exit_price=95.5)
    f = SC.session_figure(candles, [normal, manual])
    names = [t.name for t in f.data]
    assert "manual exit" in names and names.count("exit") == 1
    m = f.data[names.index("manual exit")]
    assert m.marker.symbol == "x" and m.marker.color == "#facc15" and list(m.x) == ["10:00"] and m.showlegend
    assert "MANUAL EXIT 10:00 @ 95.50" in m.hovertext[0]
    assert list(f.data[names.index("exit")].x) == ["09:40"]
    plain = SC.session_figure(candles, [normal])                                     # no manual exit: as before
    assert "manual exit" not in [t.name for t in plain.data]


_APP = """
import sys, json
sys.path.insert(0, {repo!r})
import streamlit as st
import collapse, history_view, triggers_view
collapse.PREFS_PATH = {prefs!r}
history_view.inject_css()
s = json.load(open({state!r}, encoding="utf-8"))
triggers_view.render(s, lambda df, **k: st.dataframe(df), None, data_dir={data!r}, status={status!r}, chart_h=400,
                     every=5)
"""


def _app(status="live", session="LIVE"):
    from streamlit.testing.v1 import AppTest
    import paper_results as PR
    e, gs, d = _engine()
    sigs = [g.to_json() for g in gs]
    opens = []
    for g, bid in zip(gs, (101.25, 95.5, 120.0)):
        x = g.to_json()
        x.update(premium_now=bid, premium_est=False, pnl_now=round((bid - 150.0) * 325), card="card", live_pts=10)
        opens.append(x)
    candles = [{"t": f"{9 + (15 + i) // 60:02d}:{(15 + i) % 60:02d}", "o": 25800, "h": 25805, "l": 25795, "c": 25801,
                "v": 10, "pv": 258010} for i in range(60)]
    state = {"time_ist": f"{DAY} 12:40:00", "session_date": DAY, "source": "UPSTOX LIVE", "candles": candles,
             "triggers": {"day": DAY, "session": session, "signals": [dict(x, card="card") for x in sigs],
                          "open_trades": opens, "fut": 25810.0, "spot": 25700.0, "basis": 110.0, "basis_raw": 110.0,
                          "bars_5m": 12, "levels": [], "config": {}, "journal": e.journal_path,
                          "report_today": PR.day_report(sigs, T.TriggerConfig())}}
    p = os.path.join(d, "state.json")
    json.dump(state, open(p, "w", encoding="utf-8"), default=str)
    script = os.path.join(d, "app.py")
    open(script, "w", encoding="utf-8").write(_APP.format(repo=REPO, state=p, data=d, status=status,
                                                          prefs=os.path.join(d, "ui_prefs.json")))
    from streamlit.testing.v1 import AppTest
    return AppTest.from_file(script, default_timeout=120).run(), e, gs, d


def _sid(g):
    return "".join(ch if ch.isalnum() else "_" for ch in g.id)


def _toasts(at):
    return [t.value for t in at.toast]


def test_cards_exit_flow_with_desk():
    at, e, gs, d = _app()
    desk = Desk(e, d)
    try:
        at.run()
        assert not at.exception, [x.value for x in at.exception]
        assert any("Desk: connected · last heartbeat" in m.value for m in at.markdown)
        for g in gs:
            b = at.button(key=f"exit_{_sid(g)}")
            assert b.label == "Exit trade" and not b.disabled
        at.button(key=f"exit_{_sid(gs[1])}").click().run()
        assert any("Confirm exit @ ₹95.50?" in m.value for m in at.markdown)
        import desk_commands as DC
        assert DC.get([], d) == {} and not DC.pending("exit", d), "nothing sent before Confirm"
        at.button(key=f"exit_no_{_sid(gs[1])}").click().run()                          # Cancel
        assert not any("Confirm exit" in m.value for m in at.markdown)
        at.button(key=f"exit_{_sid(gs[1])}").click().run()
        at.button(key=f"exit_ok_{_sid(gs[1])}").click().run()                          # waits for the desk
        assert f"Exited NIFTY 26000 CE @ ₹95.50 · P&L ₹{TV().inr(gs[1].net_pnl, sign=True)}" in _toasts(at)
        assert gs[1].exit_reason == "Manual exit" and gs[1].exit_premium == 95.5
        assert gs[0] in e.open_trades and gs[2] in e.open_trades
        last = json.loads(open(e.journal_path, encoding="utf-8").read().splitlines()[-1])
        assert last["event"] == "EXIT" and last["id"] == gs[1].id and last["exit_reason"] == "Manual exit"
        at.button(key=f"exit_{_sid(gs[1])}").click().run()                             # the card again (stale page)
        at.button(key=f"exit_ok_{_sid(gs[1])}").click().run()
        assert any("already closed" in t for t in _toasts(at)) and gs[1].exit_premium == 95.5
    finally:
        desk.close()


def TV():
    import triggers_view
    return triggers_view


def test_pending_then_answered_on_refresh():
    at, e, gs, d = _app()
    desk = Desk(e, d, thread=False)                    # a desk that is slow to handle commands
    desk.tick()
    TV().WAIT_S = 0.3
    try:
        k = _sid(gs[0])
        at.button(key=f"exit_{k}").click().run()
        at.button(key=f"exit_ok_{k}").click().run()
        assert any("the desk has not confirmed yet" in t for t in _toasts(at))
        b = at.button(key=f"exit_{k}")
        assert b.label == "Exiting…" and b.disabled                                    # no double send
        desk.tick()                                                                    # the desk answers later
        at.run()
        assert any(t.startswith("Exited NIFTY 25900 PE @ ₹101.25") for t in _toasts(at)), _toasts(at)
        assert gs[0] not in e.open_trades
    finally:
        TV().WAIT_S = 8.0


def test_fallback_when_desk_stopped():
    at, e, gs, d = _app()
    for g in gs:
        e._log("ENTRY", g)
    assert any("Desk: stopped" in m.value for m in at.markdown)
    k = _sid(gs[2])
    at.button(key=f"exit_{k}").click().run()
    at.button(key=f"exit_ok_{k}").click().run()
    assert any(t.startswith("Exited NIFTY 26100 CE @ ₹120.00") for t in _toasts(at)), _toasts(at)
    recs = [json.loads(l) for l in open(e.journal_path, encoding="utf-8")]
    ex = [r for r in recs if r["event"] == "EXIT"]
    assert len(ex) == 1 and ex[0]["id"] == gs[2].id and ex[0]["exit_reason"] == "Manual exit"
    assert ex[0]["exit_premium"] == 120.0 and ex[0]["exit_time"]


def test_desk_not_responding_does_nothing():
    import paths as P
    at, e, gs, d = _app()
    P.write_lock(d)                                    # a desk holds the lock but has no heartbeat (old code)
    try:
        at.run()
        assert any("Desk: not responding" in m.value for m in at.markdown)
        k = _sid(gs[0])
        at.button(key=f"exit_{k}").click().run()
        at.button(key=f"exit_ok_{k}").click().run()
        assert any("desk not responding" in t for t in _toasts(at))
        assert not os.path.exists(e.journal_path) or "EXIT" not in open(e.journal_path, encoding="utf-8").read()
    finally:
        P.remove_lock(d)


def test_exit_allowed_only_for_todays_live_trades():
    ok = TV()._exit_allowed
    assert ok({"session": "LIVE", "day": DAY}, "stopped") == (True, None), "desk stopped: the fallback exits"
    assert ok({"session": "SIM-3", "day": DAY}, "live")[0] is False
    assert ok({"session": "LIVE", "day": "2001-01-01"}, "closed")[0] is False
