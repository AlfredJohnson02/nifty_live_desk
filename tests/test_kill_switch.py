"""Kill switches on the live Trade Triggers tab (triggers_view.kill_switches, trade_block.py, paper_exit.py):
  * trade_block: block / unblock intervals for the session date, logged, double click = no-op, another day = nothing
    blocked (auto-reset), the engine time decides (a restart's replay blocks the same minutes);
  * the engines: with the block ON a firing trigger is recorded SKIPPED "Blocked – not taken" (not a shadow) and no
    trade opens; Engine A's _open records SKIPPED and opens nothing; open trades keep their stop / target; unblock ->
    trades open again; without a gate (Simulator) nothing changes;
  * Exit all: confirm "Exit all 3 positions? Est. P&L ₹X", one request per trade with reason
    "Manual exit – kill switch", closes at the shown prices, no double exits, summary toast, trades without a live
    price listed and left open, disabled with no open positions;
  * Block / Unblock buttons (confirm on unblock), persistence across reruns, the Today panel note, the page banner;
  * Exit all + Block today in one confirmed click.
Run:  python -m pytest tests/test_kill_switch.py -q"""
import json
import os
import sys
import tempfile
from datetime import datetime, time as dtime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import paper_exit as PX  # noqa: E402
import trade_block as TBK  # noqa: E402
import trigger_trades as TT  # noqa: E402
import test_manual_exit as M  # noqa: E402
from test_triggers import D, make, stub  # noqa: E402


# ---------------------------------------------------------------------------------------------- the block file
def test_block_file_intervals_log_and_reset():
    d = tempfile.mkdtemp()
    day = str(D)
    assert not TBK.status(day, d)["blocked"]
    st1 = TBK.set_blocked(True, day, "13:42:05", d)
    assert st1["blocked"] and st1["since"] == "13:42:05"
    assert TBK.set_blocked(True, day, "13:50:00", d)["since"] == "13:42:05", "double click: unchanged"
    at = lambda hms: datetime.combine(D, dtime(*map(int, hms.split(":"))))
    assert not TBK.is_blocked(at("13:42:04"), d) and TBK.is_blocked(at("13:42:05"), d) and TBK.is_blocked(at("15:00:00"), d)
    TBK.set_blocked(False, day, "14:10:00", d)
    assert not TBK.status(day, d)["blocked"] and not TBK.is_blocked(at("14:10:00"), d)
    assert TBK.is_blocked(at("14:00:00"), d), "a replay of 13:42-14:10 stays blocked"
    log = TBK.status(day, d)["log"]
    assert [x["action"] for x in log] == ["BLOCK", "UNBLOCK"] and all(x["at"] for x in log)
    nxt = D + timedelta(days=1)
    assert not TBK.is_blocked(datetime.combine(nxt, dtime(10)), d) and not TBK.status(str(nxt), d)["blocked"]
    TBK.set_blocked(True, str(nxt), "09:30:00", d)                          # a new session starts clean
    assert TBK.status(str(nxt), d)["intervals"] == [["09:30:00", None]]


# ---------------------------------------------------------------------------------------------- engines
def test_trigger_engine_blocked_signals_not_taken():
    d = tempfile.mkdtemp()
    eng, drv = make([("SA stub", stub("LONG", ["10:00"])), ("SB stub", stub("LONG", ["10:30"]))])
    eng.entry_gate = TBK.gate(d)
    first = drv.bar("10:00")[0]
    assert first.status == "ACTIVE"                                         # before the block
    TBK.set_blocked(True, str(D), "10:20:00", d)
    sig = drv.bar("10:30")[0]                                               # fires at 10:35 (bar close)
    assert sig.status == "SKIPPED" and sig.skip_reason == "Blocked – not taken" and not sig.shadow
    assert sig not in eng.open_trades and first in eng.open_trades
    drv.tick("10:36:00", bid=first.opt_t1 + 1)                              # the open trade keeps its target
    assert first.exit_reason == "TARGET 1:2"
    TBK.set_blocked(False, str(D), "10:40:00", d)
    eng2, drv2 = make([("SC stub", stub("LONG", ["10:45"]))])
    eng2.entry_gate = TBK.gate(d)
    assert drv2.bar("10:45")[0].status == "ACTIVE", "unblocked: trades open again"
    eng3, drv3 = make([("SD stub", stub("LONG", ["10:30"]))])              # no gate (Simulator): unchanged
    TBK.set_blocked(True, str(D), "10:41:00", d)
    assert drv3.bar("10:30")[0].status == "ACTIVE"


def test_engine_a_blocked_open_records_skip():
    import config
    import strategy as S
    d = tempfile.mkdtemp()
    strat = S.LiveStrategy(config.Config().strategy, alert=lambda *a, **k: None)
    seen = []
    strat.on_trade = lambda kind, plan, ts, origin, **extra: seen.append((kind, extra.get("reason")))
    strat.entry_gate = TBK.gate(d)
    ts = datetime.combine(D, dtime(11, 0))
    plan = S.TradePlan("LONG", "CE", 26000, "NIFTY 26000 CE", 150.0, 135.0, 180.0, 26000.0, 25990.0, 0.5, [], ts)
    TBK.set_blocked(True, str(D), "10:00:00", d)
    strat._open(plan, ts)
    assert strat.open is None and strat.trades == [] and seen == [("SKIPPED", "Blocked – not taken")]
    TBK.set_blocked(False, str(D), "11:30:00", d)
    strat._open(plan, ts + timedelta(hours=1))
    assert strat.open is plan and seen[-1][0] == "ENTRY"


# ---------------------------------------------------------------------------------------------- the tab
def _md(at):
    return " ".join(m.value for m in at.markdown)


def _boxes(at):
    return " ".join(x.value for x in list(at.success) + list(at.info) + list(at.error) + list(at.warning))


def test_exit_all_flow_with_desk():
    import triggers_view as TV
    at, e, gs, d = M._app()
    desk = M.Desk(e, d)
    try:
        at.run()
        assert not at.exception, [x.value for x in at.exception]
        b = at.button(key="ks_exit_all")
        assert not b.disabled and "(3)" in b.label
        b.click().run()
        est = (101.25 - 150) * 325 + (95.5 - 150) * 325 + (120 - 150) * 325
        assert f"Exit all 3 positions? Est. P&L ₹{TV.inr(est, sign=True)}" in _md(at)
        at.button(key="ks_exit_no").click().run()                                  # Cancel: nothing sent
        import desk_commands as DC
        assert not DC.pending("exit", d) and len(e.open_trades) == 3
        at.button(key="ks_exit_all").click().run()
        at.button(key="ks_exit_ok").click().run()
        total = sum(g.net_pnl for g in gs)
        msg = f"Exited 3 positions · total P&L ₹{TV.inr(total, sign=True)}"
        assert msg in [t.value for t in at.toast]
        assert e.open_trades == [] and all(g.exit_reason == "Manual exit – kill switch" for g in gs)
        assert [g.exit_premium for g in gs] == [101.25, 95.5, 120.0] and all(g.exit_time for g in gs)
        rep = _boxes(at)
        assert msg in rep and all(g.option in rep for g in gs), "every trade listed"
        df = TT.live_frame([g.to_json() for g in gs], [])
        assert set(df["exit_reason"]) == {"Manual exit – kill switch"} and round(df["net"].sum(), 2) == round(total, 2)
        at.button(key="ks_exit_all").click().run()                                 # the stale page again
        at.button(key="ks_exit_ok").click().run()
        assert "Exited 0 positions" in _boxes(at) and _boxes(at).count("already closed") == 3
        assert [g.exit_premium for g in gs] == [101.25, 95.5, 120.0], "no double exits"
    finally:
        desk.close()


def test_exit_all_lists_every_trade():
    """One trade closed meanwhile (its target), one without a price (desk stopped): all three are reported."""
    at, e, gs, d = M._app()
    for g in gs:
        e._log("ENTRY", g)
    PX.close_from_journal(e.journal_path, gs[0].id, 130.0, "TARGET 1:2")
    st_ = json.load(open(os.path.join(d, "state.json"), encoding="utf-8"))
    st_["triggers"]["open_trades"][1]["premium_now"] = None
    json.dump(st_, open(os.path.join(d, "state.json"), "w", encoding="utf-8"))
    at.run()
    at.button(key="ks_exit_all").click().run()
    at.button(key="ks_exit_ok").click().run()
    rep = _boxes(at)
    assert "Exited 1 position ·" in rep and "(3 trades at confirm)" in rep
    assert f"{gs[0].option}: already closed" in rep and f"{gs[1].option}: no price" in rep
    assert f"{gs[2].option}: exited @ ₹120.00" in rep


def test_block_unblock_with_desk_ack_persist_and_note():
    at, e, gs, d = M._app()
    e.entry_gate = TBK.gate(d)
    desk = M.Desk(e, d)
    try:
        day = M.DAY
        at.run()
        at.button(key="ks_block").click().run()
        s = TBK.status(day, d)
        assert s["blocked"] and s["log"][-1]["action"] == "BLOCK"
        assert "Block confirmed by the desk: new trades blocked." in _boxes(at)
        assert e.entry_gate(PX._now_ist()), "the engine's own check sees it"
        assert f"new trades blocked since {s['since'][:5]}" in _md(at)                 # Today panel note
        at.run()                                                                       # a refresh: still blocked
        assert at.button(key="ks_unblock").label.startswith(f"🚫 Trades blocked since {s['since'][:5]}")
        at.button(key="ks_unblock").click().run()
        assert TBK.status(day, d)["blocked"], "unblock needs its confirm"
        at.button(key="ks_unblock_no").click().run()
        assert TBK.status(day, d)["blocked"]
        at.button(key="ks_unblock").click().run()
        at.button(key="ks_unblock_ok").click().run()
        s2 = TBK.status(day, d)
        assert not s2["blocked"] and [x["action"] for x in s2["log"]] == ["BLOCK", "UNBLOCK"]
        assert "Unblock confirmed by the desk: new trades allowed." in _boxes(at)
        assert not e.entry_gate(PX._now_ist())
        assert at.button(key="ks_block").label == "🚫 Block further trades today"
    finally:
        desk.close()


def test_block_when_desk_stopped_or_old():
    import paths as P
    at, e, gs, d = M._app()
    at.button(key="ks_block").click().run()
    assert "the desk is stopped: it applies from the next start" in _boxes(at) and TBK.status(M.DAY, d)["blocked"]
    P.write_lock(d)
    try:
        at.button(key="ks_unblock").click().run()
        at.button(key="ks_unblock_ok").click().run()
        assert "press ⟳ Restart" in _boxes(at)
    finally:
        P.remove_lock(d)


def test_exit_all_plus_block_with_desk():
    at, e, gs, d = M._app()
    e.entry_gate = TBK.gate(d)
    desk = M.Desk(e, d)
    try:
        at.run()
        at.button(key="ks_both").click().run()
        assert "Block new trades and exit all 3 positions?" in _md(at)
        at.button(key="ks_both_ok").click().run()
        assert TBK.status(M.DAY, d)["blocked"] and "Block confirmed by the desk" in _boxes(at)
        assert e.open_trades == [] and {g.exit_reason for g in gs} == {"Manual exit – kill switch"}
        assert [g.exit_premium for g in gs] == [101.25, 95.5, 120.0]
    finally:
        desk.close()


def test_disabled_without_positions_and_banner():
    from streamlit.testing.v1 import AppTest
    at, e, gs, d = M._app()
    st_ = json.load(open(os.path.join(d, "state.json"), encoding="utf-8"))
    st_["triggers"]["open_trades"] = []
    json.dump(st_, open(os.path.join(d, "state.json"), "w", encoding="utf-8"))
    at.run()
    assert at.button(key="ks_exit_all").disabled
    TBK.set_blocked(True, M.DAY, "13:42:00", d)
    script = os.path.join(d, "banner.py")
    open(script, "w", encoding="utf-8").write(
        f"import sys\nsys.path.insert(0, {M.REPO!r})\nimport triggers_view\n"
        f"triggers_view.block_banner({M.DAY!r}, {d!r})\n")
    b = AppTest.from_file(script, default_timeout=60).run()
    assert any("🚫 New trades blocked for today (since 13:42)" in m.value for m in b.markdown)
