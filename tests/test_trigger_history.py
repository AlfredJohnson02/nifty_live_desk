"""Trade Triggers History on the shared dashboard (trigger_trades.py adapter + history_dashboard.py):
  * the adapter maps trigger records to the standard trade columns (entry / exit, SL, target, P&L, trigger, CE/PE);
  * real-market trades only: the simulator's journal / archives are never read, a SIM-session row in the LIVE journal is
    dropped, shadow trades and skipped signals are not trades, pre-rupee rows are left out of the money numbers;
  * P&L / win rate per trigger; the Excel export opens (3 sheets, Trigger column, trade_triggers_<start>_to_<end>.xlsx);
  * the tab renders (filters incl. trigger, KPIs, per-trigger chart, drill-down, empty period) and both history tabs
    render on one page without widget key clashes.
Run:  python -m pytest tests/test_trigger_history.py -q"""
import io
import json
import os
import sys
import tempfile
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import history_store as HS  # noqa: E402
import trades_core as TC  # noqa: E402
import trigger_trades as TT  # noqa: E402
from test_history import NOW, journal_3_days, sig, write  # noqa: E402

TODAY = "2026-12-05"
REAL_NETS = [2000.0, -1000.0, 300.0, -200.0, 1500.0, -700.0, 800.0]      # 300 is a REPLAY trade


def trigger_dir():
    """LIVE trigger journal (3 days archived) + today's unarchived trade + a SIM-session row in the LIVE journal +
    a pre-rupee row + a full simulator journal and archives (net 55,555)."""
    d = tempfile.mkdtemp()
    live = journal_3_days(d)
    HS.ensure_archives(d, "LIVE", now=NOW)
    write(live, [sig(TODAY, "10:15", "S2 ORB retest", side="PE", net=800.0, charges=90.0, reason="TARGET 1:2",
                     exit_hhmm="10:40")])
    stray = sig(TODAY, "11:00", "S3 Failed breakout", net=99999.0, reason="TARGET 1:2")
    stray["session"] = "SIM-11"
    write(live, [stray])
    old = sig(TODAY, "12:00", "S3 Failed breakout")              # before the rupee test: exited, no P&L
    old.update(exit_time=f"{TODAY}T12:30:00", exit_reason="STOP", result_points=-20.0)
    write(live, [old])
    sim = os.path.join(d, "trade_triggers_SIM.jsonl")
    write(sim, [dict(sig("2026-12-02", "09:30", "S1 ORB breakout", net=55555.0, reason="TARGET 1:2"),
                     session="SIM-7")])
    HS.ensure_archives(d, "SIM", now=NOW)
    return d


def test_adapter_maps_fields():
    r = sig("2026-12-02", "09:40", "S4 VWAP pullback", side="PE", net=-1000.0, charges=90.0, reason="STOP LOSS",
            exit_hhmm="09:50", cap=46800.0)
    r.update(fut_entry=25800.5, exit_fut=25830.0, opt_sl_now=140.0)
    row = TT.trigger_row(r)
    assert row["date"] == "2026-12-02" and row["opened"] == "09:40:00" and row["closed"] == "09:50:00"
    assert row["option"] == "NIFTY 26000 PE" and row["side"] == "PE" and row["strike"] == 26000
    assert row["entry"] == 150.0 and row["exit_price"] == 160.0
    assert row["sl"] == 140.0 and row["initial_sl"] == 135.0 and row["target"] == 180.0
    assert row["net"] == -1000.0 and row["charges"] == 90.0 and row["gross"] == -910.0
    assert row["capital_used"] == 46800.0 and row["qty"] == 325 and row["exit_reason"] == "STOP LOSS"
    assert row["trigger"] == "S4 VWAP pullback" and row["fut_entry"] == 25800.5 and row["fut_exit"] == 25830.0
    open_ = TT.trigger_row(sig(TODAY, "11:25", "S8 CVD divergence"))
    assert open_["closed"] is None and open_["exit_price"] is None and open_["exit_reason"] == "OPEN"


def test_load_real_only():
    d = trigger_dir()
    df = TT.load_real_trigger_trades(data_dir=d)
    closed = TC.closed_only(df)
    assert sorted(closed["net"]) == sorted(REAL_NETS), list(closed["net"])
    assert 99999 not in list(df["net"]) and 55555 not in list(df["net"])            # SIM never in
    assert not df["session"].str.startswith("SIM").any()
    assert "S11 IB breakout" not in set(df["trigger"])                             # shadow trade: not a trade
    assert len(TT.pre_rupee(df)) == 1 and TT.pre_rupee(df)["trigger"].iloc[0] == "S3 Failed breakout"
    assert set(closed["date"]) == {"2026-12-02", "2026-12-03", TODAY}              # archives + unarchived journal
    assert len(TC.closed_only(TT.load_real_trigger_trades("2026-12-03", "2026-12-03", d))) == 2
    assert TT.load_real_trigger_trades(data_dir=tempfile.mkdtemp()).empty


def test_by_trigger_and_kpis():
    df = TT.load_real_trigger_trades(data_dir=trigger_dir())
    g = TC.group_stats(df, "trigger").set_index("trigger")
    assert g.loc["S5 VWAP reclaim/loss", "trades"] == 2 and g.loc["S5 VWAP reclaim/loss", "win_rate"] == 50.0
    assert g.loc["S5 VWAP reclaim/loss", "net"] == 100.0 and g.loc["S1 ORB breakout", "net"] == 2000.0
    assert list(g.index)[0] == "S1 ORB breakout", "best first"
    k = TC.compute_kpis(df)
    assert k["trades"] == 7 and k["net"] == 2700.0 and k["wins"] == 4 and k["losses"] == 3
    assert TC.group_stats(TC.to_frame([]), "trigger").empty


def test_excel_opens_with_trigger_column():
    from openpyxl import load_workbook
    df = TT.load_real_trigger_trades(data_dir=trigger_dir())
    assert TC.excel_name("2026-12-01", "2026-12-07", "trade_triggers") == "trade_triggers_2026-12-01_to_2026-12-07.xlsx"
    assert TC.excel_name("2026-12-01", "2026-12-07") == "nifty_trades_2026-12-01_to_2026-12-07.xlsx"   # unchanged
    wb = load_workbook(io.BytesIO(TC.to_excel(df, "2026-12-01", "2026-12-07", extra_cols=(("trigger", "Trigger"),))))
    assert wb.sheetnames == ["Trades", "Daily Summary", "Summary"]
    ws = wb["Trades"]
    head = [c.value for c in ws[1]]
    assert head[-1] == "Trigger" and ws.max_row == 8 and ws.freeze_panes == "A2" and ws["A1"].font.bold
    pnl = head.index("P&L") + 1
    assert {ws.cell(r, head.index("Trigger") + 1).value for r in range(2, 9)} >= {"S1 ORB breakout", "S2 ORB retest"}
    assert any(ws.cell(r, pnl).font.color.rgb == "FF15803D" for r in range(2, 9))
    assert any(ws.cell(r, pnl).font.color.rgb == "FFB91C1C" for r in range(2, 9))
    empty = load_workbook(io.BytesIO(TC.to_excel(TC.to_frame([]), None, None, extra_cols=(("trigger", "Trigger"),))))
    assert [c.value for c in empty["Trades"][1]][-1] == "Trigger"


# --------------------------------------------------------------------------------------------- the tab
_APP = """
import sys
from datetime import date
sys.path.insert(0, {repo!r})
import streamlit as st
{body}
"""


def _run(body):
    from streamlit.testing.v1 import AppTest
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(tempfile.mkdtemp(), "app.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(_APP.format(repo=repo, body=body))
    at = AppTest.from_file(script, default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _html(at):
    return " ".join(m.value for m in at.markdown)


def test_trigger_history_tab():
    d = trigger_dir()
    at = _run(f"import trigger_history_view\ntrigger_history_view.render({d!r}, today=date(2026, 12, 5))")
    html = _html(at)
    assert "Trade Triggers History" in html and "+₹2,700" in html and "99,999" not in html and "55,555" not in html
    assert "P&amp;L by trigger" in html and "Alerts" not in html and "Claude" not in html
    assert any("before rupee P&L" in c.value for c in at.caption)
    dl = [b for b in at.get("download_button") if b.label == "⬇ Download Excel"]
    assert dl and dl[0].proto.label and "tt_hist_xlsx" in (dl[0].key or dl[0].proto.id)
    assert any("Win rate" in t.value.columns and "Trigger" in t.value.columns for t in at.dataframe)
    at.multiselect(key="tt_hist_group").set_value(["S1 ORB breakout"]).run()
    assert "+₹2,000" in _html(at)
    at.multiselect(key="tt_hist_group").set_value(["S1 ORB breakout", "S2 ORB retest"]).run()
    at.multiselect(key="tt_hist_origin").set_value(["LIVE"]).run()
    assert "+₹2,800" in _html(at)
    at.multiselect(key="tt_hist_side").set_value(["CE"]).run()
    at.multiselect(key="tt_hist_group").set_value(["S2 ORB retest"]).run()          # a PE trade only
    assert any("hidden by the Origin / CE-PE / Trigger filters" in x.value for x in at.info)
    at.multiselect(key="tt_hist_side").set_value(["CE", "PE"]).run()
    at.multiselect(key="tt_hist_origin").set_value(["LIVE", "REPLAY"]).run()
    g = at.multiselect(key="tt_hist_group")
    at = g.set_value(list(g.options)).run()
    at.selectbox(key="tt_hist_day").set_value("2026-12-02").run()
    assert not at.exception and "Wednesday, 2 December 2026" in _html(at)
    assert any("Trigger" in t.value.columns and len(t.value) == 4 for t in at.dataframe)   # the day's trades
    at.radio(key="tt_hist_cal_view").set_value("Daily bars").run()
    assert not at.exception
    e = _run(f"import trigger_history_view\ntrigger_history_view.render({tempfile.mkdtemp()!r}, "
             f"today=date(2026, 12, 5))")
    assert any("No trades in this period." in x.value for x in e.info)


def test_both_history_tabs_on_one_page():
    """Distinct key prefixes: both dashboards render together without a duplicate-key error."""
    from test_trades_core import data_dir
    td, ed = trigger_dir(), data_dir()
    at = _run(f"import trades_history_view, trigger_history_view\n"
              f"trades_history_view.render({ed!r}, today=date(2026, 12, 5))\n"
              f"trigger_history_view.render({td!r}, today=date(2026, 12, 5))")
    html = _html(at)
    assert "+₹20,525" in html and "+₹2,700" in html
    keys = [w.key for w in at.get("multiselect")]
    assert "th_origin" in keys and "tt_hist_origin" in keys and "tt_hist_group" in keys
